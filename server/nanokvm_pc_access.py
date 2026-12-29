"""Strict, nonsecret RPC adapter used only by the existing root broker.

The daemon owns credential storage and authentication policy. This adapter has
no vault, file-transfer, HID, shell, enrollment, or subprocess capability.
"""

import json
import os
import re
import socket
import struct
import time


SOCKET_PATH = "/run/timenti-kvm-pc-access/access.sock"
RPC_TIMEOUT = 3.0
MAX_BODY = 16 * 1024
MAX_HEADERS = 4096
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
SAFE_CODE = re.compile(r"[A-Za-z0-9_-]{1,96}\Z")
SAFE_SID = re.compile(r"S-1-[0-9]+(?:-[0-9]+){1,15}\Z")
SAFE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]{8,32}Z?\Z")
ERROR_CODES = frozenset({
    "invalid_request", "unknown_action", "operation_in_progress",
    "needs_provisioning", "authentication_backend_unavailable",
    "independent_target_verification_failed", "previous_authentication_outcome_unknown",
    "durable_journal_unavailable", "profile_revision_conflict", "request_canceled",
    "stale_instance", "invalid_sequence", "result_unavailable", "pc_access_failed",
    "operation_id_conflict", "operation_id_stale", "authentication_preflight_blocked",
})

_ID_SCHEMA = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,64}$", "maxLength": 64}
_SEQUENCE_SCHEMA = {"type": "integer", "minimum": 1, "maximum": 2**64 - 1}


def _tool(name, description, fields, required, read_only):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": fields, "required": required, "additionalProperties": False},
            "annotations": {"readOnlyHint": read_only, "destructiveHint": False,
                            "idempotentHint": True, "openWorldHint": False}}


TOOLS = [
    _tool("pc_status", "Read local unlock readiness, operation sequence, and independently verified console state when configured. "
          "Use instance and next_sequence from this result for one pc_unlock request. Credentials are provisioned locally and never passed as tool arguments.",
          {"profile_id": dict(_ID_SCHEMA, default="default")}, [], True),
    _tool("pc_unlock", "Request one bounded unlock attempt using an already provisioned local profile. "
          "Use the same instance, sequence, and profile_id when retrying an uncertain request; poll pc_unlock_result afterward. "
          "Accepted means verification has started; it does not establish an unlock. Missing provisioning or verification blocks the attempt. Never provide a password or PIN here.",
          {"instance": _ID_SCHEMA, "sequence": _SEQUENCE_SCHEMA, "profile_id": _ID_SCHEMA},
          ["instance", "sequence", "profile_id"], False),
    _tool("pc_unlock_result", "Read the result of the original unlock operation without starting another attempt. "
          "Only a verified succeeded or already_unlocked result establishes the observed unlock outcome.",
          {"instance": _ID_SCHEMA, "sequence": _SEQUENCE_SCHEMA}, ["instance", "sequence"], True),
]
NAMES = frozenset(item["name"] for item in TOOLS)


def _invalid():
    raise ValueError("pc_access_invalid_arguments")


def _request(name, args):
    if type(args) is not dict:
        _invalid()
    if name == "pc_status":
        if set(args) - {"profile_id"}:
            _invalid()
        params = {"profileId": args.get("profile_id", "default")}
        method = "status"
    elif name == "pc_unlock":
        if set(args) != {"instance", "sequence", "profile_id"}:
            _invalid()
        params = {"instance": args["instance"], "sequence": args["sequence"], "profileId": args["profile_id"]}
        method = "unlock"
    elif name == "pc_unlock_result":
        if set(args) != {"instance", "sequence"}:
            _invalid()
        params = dict(args)
        method = "result"
    else:
        _invalid()
    for field in ("instance", "profileId"):
        if field in params and (type(params[field]) is not str or not SAFE_ID.fullmatch(params[field])):
            _invalid()
    if "sequence" in params and (type(params["sequence"]) is not int or not 1 <= params["sequence"] <= 2**64 - 1):
        _invalid()
    return {"version": 1, "action": method, "params": params}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _timeout(client, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    client.settimeout(remaining)


def _exchange(payload):
    if os.geteuid() != 0:
        raise PermissionError()
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(body) > 2048:
        _invalid()
    wire = (b"POST /v1 HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
            b"Connection: close\r\nContent-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body)
    deadline = time.monotonic() + RPC_TIMEOUT
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        _timeout(client, deadline)
        client.connect(SOCKET_PATH)
        credentials = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", credentials)[1] != 0:
            raise PermissionError()
        _timeout(client, deadline)
        client.sendall(wire)
        received = bytearray()
        while b"\r\n\r\n" not in received:
            _timeout(client, deadline)
            block = client.recv(1024)
            if not block:
                raise ValueError("truncated_headers")
            received.extend(block)
            if len(received) > MAX_HEADERS and b"\r\n\r\n" not in received:
                raise ValueError("oversize_headers")
        head, body = bytes(received).split(b"\r\n\r\n", 1)
        if len(head) > MAX_HEADERS:
            raise ValueError("oversize_headers")
        lines = head.decode("ascii").split("\r\n")
        if not re.fullmatch(r"HTTP/1\.[01] [245][0-9]{2}(?: [ -~]*)?", lines[0]):
            raise ValueError("invalid_http_status")
        headers = {}
        for line in lines[1:]:
            key, separator, value = line.partition(":")
            key = key.lower()
            if not separator or not re.fullmatch(r"[a-z0-9-]+", key) or key in headers:
                raise ValueError("invalid_headers")
            headers[key] = value.strip()
        length = headers.get("content-length", "")
        if not re.fullmatch(r"[0-9]{1,5}", length) or int(length) > MAX_BODY or "transfer-encoding" in headers:
            raise ValueError("invalid_body_length")
        if headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
            raise ValueError("invalid_content_type")
        length = int(length)
        while len(body) < length:
            _timeout(client, deadline)
            block = client.recv(min(4096, length - len(body)))
            if not block:
                raise ValueError("truncated_body")
            body += block
        if len(body) != length:
            raise ValueError("unexpected_body_length")
    return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid_json_number")))


def _text(value, pattern, limit):
    return type(value) is str and len(value) <= limit and bool(pattern.fullmatch(value))


def _operation(data):
    required = {"instance", "sequence", "profileId", "sessionId", "state", "attemptReserved", "startedAt"}
    optional = {"profileRevision", "targetId", "accountSid", "code", "completedAt", "cleanupComplete", "reconciledAt"}
    if type(data) is not dict or not required <= set(data) or set(data) - required - optional:
        raise ValueError("invalid_operation_schema")
    for field in ("instance", "profileId", "profileRevision", "targetId"):
        if field in data and not _text(data[field], SAFE_ID, 64):
            raise ValueError("invalid_operation_id")
    for field in ("state", "code"):
        if field in data and not _text(data[field], SAFE_CODE, 96):
            raise ValueError("invalid_operation_code")
    if "accountSid" in data and not _text(data["accountSid"], SAFE_SID, 184):
        raise ValueError("invalid_operation_sid")
    for field in ("startedAt", "completedAt", "reconciledAt"):
        if field in data and not _text(data[field], SAFE_TIME, 64):
            raise ValueError("invalid_operation_time")
    if type(data["sequence"]) is not int or not 1 <= data["sequence"] <= 2**64 - 1:
        raise ValueError("invalid_operation_sequence")
    if type(data["sessionId"]) is not int or not 0 <= data["sessionId"] <= 2**32 - 1 or type(data["attemptReserved"]) is not bool:
        raise ValueError("invalid_operation_values")
    if "cleanupComplete" in data and type(data["cleanupComplete"]) is not bool:
        raise ValueError("invalid_cleanup_flag")
    names = {"profileId": "profile_id", "profileRevision": "profile_revision", "targetId": "target_id",
             "accountSid": "account_sid", "sessionId": "session_id", "attemptReserved": "attempt_reserved",
             "startedAt": "started_at", "completedAt": "completed_at"}
    names["cleanupComplete"] = "cleanup_complete"
    names["reconciledAt"] = "reconciled_at"
    return {names.get(key, key): value for key, value in data.items()}


def _result(action, data):
    if action != "status":
        return _operation(data)
    required = {"instance", "nextSequence", "backendConfigured", "provisioned", "state"}
    optional = {"code", "active", "last", "consoleState", "consoleVerified", "consoleSessionId", "consoleAccountSid"}
    if type(data) is not dict or not required <= set(data) or set(data) - required - optional:
        raise ValueError("invalid_status_schema")
    if not _text(data["instance"], SAFE_ID, 64) or not _text(data["state"], SAFE_CODE, 96):
        raise ValueError("invalid_status_values")
    if "code" in data and not _text(data["code"], SAFE_CODE, 96):
        raise ValueError("invalid_status_code")
    if type(data["nextSequence"]) is not int or not 1 <= data["nextSequence"] <= 2**64 - 1:
        raise ValueError("invalid_next_sequence")
    if type(data["backendConfigured"]) is not bool or type(data["provisioned"]) is not bool:
        raise ValueError("invalid_status_flags")
    if "consoleState" in data and data["consoleState"] not in {"locked", "unlocked", "logon", "unknown"}:
        raise ValueError("invalid_console_state")
    if "consoleVerified" in data and type(data["consoleVerified"]) is not bool:
        raise ValueError("invalid_console_verification")
    if "consoleSessionId" in data and (type(data["consoleSessionId"]) is not int or not 0 <= data["consoleSessionId"] <= 2**32 - 1):
        raise ValueError("invalid_console_session")
    if "consoleAccountSid" in data and not _text(data["consoleAccountSid"], SAFE_SID, 184):
        raise ValueError("invalid_console_sid")
    names = {"nextSequence": "next_sequence", "backendConfigured": "backend_configured",
             "consoleState": "console_state", "consoleVerified": "console_verified",
             "consoleSessionId": "console_session_id", "consoleAccountSid": "console_account_sid"}
    return {names.get(key, key): _operation(value) if key in {"active", "last"} else value for key, value in data.items()}


def action(name, args):
    request = _request(name, args)
    try:
        reply = _exchange(request)
    except (TimeoutError, socket.timeout):
        raise ValueError("pc_access_timeout") from None
    except (OSError, PermissionError):
        raise ValueError("pc_access_unavailable") from None
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("pc_access_invalid_response") from None
    try:
        if type(reply) is not dict or reply.get("version") != 1 or type(reply.get("version")) is not int or type(reply.get("ok")) is not bool:
            raise ValueError("invalid_response")
        if not reply["ok"]:
            if set(reply) != {"version", "ok", "error"}:
                raise ValueError("invalid_error_response")
            code = reply["error"]
            if type(code) is not str or code not in ERROR_CODES:
                code = "pc_access_failed"
            return {"ok": False, "code": code}
        if set(reply) != {"version", "ok", "result"}:
            raise ValueError("invalid_result_response")
        return _result(request["action"], reply["result"])
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise ValueError("pc_access_invalid_response") from None
