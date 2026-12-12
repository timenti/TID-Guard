"""Owner-only fixed PC Picker RPC over a protected local Unix socket.

No tokens/cookies are accepted or returned and no user-controlled paths exist.
Caller must be an already authorized Guard WSS owner channel.
"""
import asyncio
import json
from pathlib import Path
import stat

PICKER_SOCKET = '/run/timenti-picker-guard/bridge.sock'
ALLOW = {'status', 'pick', 'revoke'}
MAX_REPLY = 32768


class PickerUnavailable(Exception):
    pass


async def invoke(path, operation):
    if path != PICKER_SOCKET or operation not in ALLOW:
        raise PickerUnavailable('not_configured')
    try:
        info = Path(path).lstat()
        parent = Path(path).parent.lstat()
        if (not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o007 or
            not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o007):
            raise PickerUnavailable('invalid_socket')
        async with asyncio.timeout(7):
            reader, writer = await asyncio.open_unix_connection(path)
            try:
                writer.write(json.dumps({'op': operation}, separators=(',', ':')).encode() + b'\n')
                await writer.drain()
                raw = await reader.readline()
                if not raw or len(raw) > MAX_REPLY or not raw.endswith(b'\n'):
                    raise PickerUnavailable('invalid_reply')
                result = json.loads(raw.decode('ascii'))
                if (not isinstance(result, dict) or set(result) != {'status', 'data'} or
                    type(result['status']) is not int or not 100 <= result['status'] <= 599 or
                    not isinstance(result['data'], dict)):
                    raise PickerUnavailable('invalid_reply')
                return result
            finally:
                writer.close()
                await writer.wait_closed()
    except (OSError, UnicodeError, ValueError, TimeoutError, asyncio.TimeoutError) as exc:
        raise PickerUnavailable('unavailable') from None
