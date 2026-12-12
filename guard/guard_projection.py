"""Route browser absolute HID reports to the desktop shown on the HDMI output."""
import asyncio
from collections import deque
import struct
import time

from guard_monitors import monitor_response


class ProjectedPointer:
    def __init__(self, http, upstream, authorized):
        self.http = http
        self.upstream = upstream
        self.authorized = authorized
        self.pending = deque()
        self.ready = asyncio.Event()
        self.task = asyncio.create_task(self.run())
        self.buttons = 0
        self.forwarded = 0
        self.agent_unavailable_until = 0.0
        self.native_buttons = 0

    def offer(self, report):
        if len(report) != 7 or report[0] != 2:
            return False
        _, buttons, x, y, wheel = struct.unpack('<BBHHb', report)
        if buttons > 31 or x > 32767 or y > 32767:
            return True
        event = dict(monitor=999, buttons=buttons, x=round(x * 65535 / 32767),
                     y=round(y * 65535 / 32767), wheelX=0, wheelY=max(-4, min(4, wheel)))
        transition = buttons != self.buttons or wheel != 0
        self.buttons = buttons
        if len(self.pending) >= 24:
            self.pending.clear()
            self.pending.append((True, bytes(7), {'release': True}))
        if self.pending and not transition and not self.pending[-1][0]:
            self.pending.pop()
        self.pending.append((transition, bytes(report), event))
        self.ready.set()
        return True

    async def send_agent(self, event):
        return await monitor_response(self.http, ('/input', 'application/json', 256), event)

    async def run(self):
        while True:
            await self.ready.wait()
            while self.pending:
                _, report, event = self.pending.popleft()
                self.authorized()
                if 'release' in event:
                    await self.send_agent(event)
                    self.forwarded = 0
                    if self.native_buttons:
                        await self.upstream.send_bytes(bytes([2, 0, 0, 0, 0, 0, 0]))
                        self.native_buttons = 0
                    continue
                if time.monotonic() >= self.agent_unavailable_until:
                    status, _ = await self.send_agent(event)
                    if status == 200:
                        self.forwarded = event['buttons']
                        if self.native_buttons:
                            await self.upstream.send_bytes(bytes([2, 0, 0, 0, 0, 0, 0]))
                            self.native_buttons = 0
                        continue
                    self.agent_unavailable_until = time.monotonic() + 1
                # Hardware HID remains available before sign-in or if Windows is down.
                await self.upstream.send_bytes(report)
                self.native_buttons = event['buttons']
            self.ready.clear()

    async def close(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        if self.forwarded or self.buttons:
            await self.send_agent({'release': True})
        if self.native_buttons and not self.upstream.closed:
            try:
                await self.upstream.send_bytes(bytes([2, 0, 0, 0, 0, 0, 0]))
            except (OSError, RuntimeError):
                pass
