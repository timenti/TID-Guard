"""Linux-only, read-only adapter for the paired Windows agent. No TCP listener."""
import asyncio
import json
import os
import pwd
import socket
import struct

from guard_monitors import monitor_response, monitor_target

ADDRESS = "\0tid.monitor.read.v1"


def peer_uid(sock):
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


async def query(http, packet):
    if packet == {"kind": "ping"}:
        return {"ready": True}
    if packet == {"kind": "status"}:
        status, result = await monitor_response(http, ("/console", "application/json", 128))
        return {"state": result["state"] if status == 200 else "unknown", "online": status == 200}
    if packet == {"kind": "monitors"}:
        target = monitor_target("/guard/monitors/list", "")
    elif (isinstance(packet, dict) and set(packet) == {"kind", "monitor"}
          and packet["kind"] == "monitor_capture" and type(packet["monitor"]) is int
          and 1 <= packet["monitor"] <= 999):
        target = monitor_target("/guard/monitors/frame", "monitor=" + str(packet["monitor"]))
    else:
        raise ValueError("Unsupported Windows report")
    status, data = await monitor_response(http, target)
    if status != 200:
        raise ValueError("Windows report unavailable")
    return data


async def serve(http, reader, writer):
    try:
        try:
            uid = peer_uid(writer.get_extra_info("socket"))
            allowed = {0}
            for account in ("tid-guard", "timenti-mcp"):
                try:
                    allowed.add(pwd.getpwnam(account).pw_uid)
                except KeyError:
                    pass
            if uid not in allowed:
                return
            async with asyncio.timeout(5):
                raw = await reader.readline()
                if not raw.endswith(b"\n") or len(raw) > 256:
                    return
                result = await query(http, json.loads(raw))
                writer.write(json.dumps(result, separators=(",", ":")).encode() + b"\n")
                await writer.drain()
        except (ValueError, KeyError, TypeError, OSError, TimeoutError):
            return
    finally:
        writer.close()


async def service(app):
    from guard_gateway import GATEWAY
    gateway = app[GATEWAY]
    async def accept(reader, writer):
        if not gateway.http or gateway.http.closed:
            writer.close()
            return
        await serve(gateway.http, reader, writer)
    listener = await asyncio.start_unix_server(accept, path=ADDRESS, limit=256)
    try:
        yield
    finally:
        listener.close()
        await listener.wait_closed()
