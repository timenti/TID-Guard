"""Windows monitor capture for the owner-only NanoKVM session."""
import asyncio
import base64
import ipaddress
import json
import os
from pathlib import Path
import re

import aiohttp

_AGENT_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_MAX_JPEG = 768 * 1024
_IN_FLIGHT = asyncio.Semaphore(2)


def monitor_target(path, query):
    if path == "/guard/monitors/topology" and not query:
        return "/topology", "application/json", 32768

    if path == "/guard/monitors/list" and not query:
        return "/list", "application/json", 16 * 1024
    if path == "/guard/monitors/frame" and re.fullmatch(r"monitor=[1-9][0-9]{0,2}", query):
        return "/frame?" + query, "image/jpeg", _MAX_JPEG
    return None


def monitor_input(body):
    if not body or len(body) > 1024:
        return None
    try:
        values = json.loads(body)
    except (ValueError, UnicodeError):
        return None
    if isinstance(values, dict) and len(values) == 1 and values.get("release") is True:
        return values
    limits = {"monitor": (1, 999), "x": (0, 65535), "y": (0, 65535),
              "buttons": (0, 7), "wheelX": (-4, 4), "wheelY": (-4, 4)}
    if not isinstance(values, dict) or values.keys() != limits.keys():
        return None
    if any(type(values[key]) is not int or not low <= values[key] <= high
           for key, (low, high) in limits.items()):
        return None
    return values


async def monitor_response(http, target, event=None):
    address = os.environ.get("NANOKVM_MONITOR_AGENT_IP", "")
    try:
        network = ipaddress.IPv4Network(os.environ.get("TID_MONITOR_USB_CIDR", ""))
        if (not 24 <= network.prefixlen <= 30 or not any(network.subnet_of(ipaddress.IPv4Network(n))
                for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
                or ipaddress.IPv4Address(address) not in network):
            return 503, None
        token = Path(os.environ["CREDENTIALS_DIRECTORY"], "monitor-token").read_text().strip()
        if not _AGENT_TOKEN.fullmatch(token):
            return 503, None
    except (ValueError, KeyError, OSError):
        return 503, None

    path, content_type, limit = target
    async with _IN_FLIGHT:
        try:
            options = {}
            method = "GET"
            if event is not None:
                method = "POST"
                options["json"] = event
            async with http.request(
                method,
                f"http://{address}:8765{path}",
                headers={"Authorization": "Bearer " + token},
                allow_redirects=False,
                timeout=(aiohttp.ClientTimeout(total=4, sock_connect=1.5)
                         if path == "/topology" and method == "GET"
                         else aiohttp.ClientTimeout(total=20 if path == "/topology" else 2)),
                **options,
            ) as response:
                if response.status == 404:
                    return 404, None
                if response.status != 200 or response.content_type != content_type:
                    return 502, None
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data.extend(chunk)
                    if len(data) > limit:
                        return 502, None
        except (aiohttp.ClientError, TimeoutError):
            return 503, None

    if path == "/console":
        try:
            info = json.loads(data)
            if (isinstance(info, dict) and set(info) == {"state"} and
                    info["state"] in ("inactive", "unknown", "locked", "unlocked")):
                return 200, info
        except (ValueError, TypeError):
            pass
        return 502, None
    if path == "/topology":
        try:
            state = json.loads(data)
            mode = state["mode"]
            if set(state) == {"mode"}:
                if mode is None or type(mode) is int and mode in (1, 2, 3):
                    return 200, state
                return 502, None
            if set(state) != {"mode", "revision", "monitors", "reason"}:
                return 502, None
            revision, monitors, reason = state["revision"], state["monitors"], state["reason"]
            if (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{32}", revision) or
                    not isinstance(monitors, list) or len(monitors) > 64 or
                    reason not in ("ready", "hdmi_unidentified", "hdmi_duplicated")):
                return 502, None
            for index, monitor in enumerate(monitors, 1):
                if (not isinstance(monitor, dict) or set(monitor) != {"id", "name", "hdmi"} or
                        type(monitor["id"]) is not int or monitor["id"] != index or
                        not isinstance(monitor["name"], str) or not 1 <= len(monitor["name"]) <= 120 or
                        type(monitor["hdmi"]) is not bool):
                    return 502, None
            if monitors:
                if (type(mode) is not int or not 1 <= mode <= len(monitors) or
                        not monitors[-1]["hdmi"] or any(m["hdmi"] for m in monitors[:-1])):
                    return 502, None
            elif mode is not None:
                return 502, None
            return 200, state
        except (ValueError, TypeError, KeyError):
            return 502, None
    if event is not None:
        return 200, {"ok": True}
    if content_type == "image/jpeg":
        if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            return 502, None
        return 200, {"jpeg": base64.b64encode(data).decode("ascii")}
    try:
        screens = json.loads(data)
        if not isinstance(screens, list) or len(screens) > 24:
            return 502, None
        mounts = []
        ids = set()
        for screen in screens:
            for field in ("id", "width", "height"):
                if type(screen[field]) is not int or screen[field] <= 0:
                    return 502, None
            if screen["id"] in ids or screen["id"] > 999:
                return 502, None
            ids.add(screen["id"])
            mounts.append({field: screen[field] for field in ("id", "width", "height")})
        return 200, {"monitors": mounts}
    except (ValueError, TypeError, KeyError):
        return 502, None
