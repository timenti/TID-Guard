"""Guard offline assembly test. No ports, real accounts, secrets or input devices."""
import asyncio
import os
import sys
import uuid
from pathlib import Path
import tempfile

from guard_gateway import GuardConfig, create_app, GATEWAY
from guard_auth import AuthStore, AuthError
from types import SimpleNamespace
from unittest.mock import patch
from guard_smtp import SmtpDelivery
import time
from guard_history import History, page
import guard_picker
import guard_storage
import guard_monitors
import guard_projection
import guest_policy
import guard_reader


async def check_reader():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    import windows_read
    address = "\0tid.test." + uuid.uuid4().hex

    async def accept(reader, writer):
        await guard_reader.serve(None, reader, writer)

    async def monitor(_http, target):
        assert target[0] in ("/console", "/list")
        if target[0] == "/console":
            return 200, {"state": "unlocked"}
        return 200, {"monitors": [{"id": 2, "width": 1920, "height": 1080}]}

    listener = await asyncio.start_unix_server(accept, path=address, limit=256)
    with patch.object(windows_read, "ADDRESS", address), patch.object(guard_reader, "monitor_response", monitor), \
            patch("pwd.getpwnam", return_value=SimpleNamespace(pw_uid=os.geteuid())):
        async with listener:
            assert (await asyncio.to_thread(windows_read.status))["verified"]
            info, image = await asyncio.to_thread(windows_read.run, {"kind": "monitors"})
            assert info["monitors"][0]["id"] == 2 and image is None
            try:
                await asyncio.to_thread(windows_read.fetch, {"kind":"input"})
            except ValueError:
                pass
            else:
                raise AssertionError("Reader must not forward input")


async def check_visits(gateway):
    from guard_visits import Visitors
    from unittest.mock import AsyncMock
    import json
    vis=Visitors(gateway)
    for selection in (list(guest_policy.TOOLS), [], ['storage'], ['mouse'], None):
        now=time.monotonic()
        ch=SimpleNamespace(principal=None,closing=False,deadline=now+50,
            socket=SimpleNamespace(closed=False),visit_key='fixture',nonce='fixture',
            visit_code='123456',source='192.0.2.1',ask_email=None,waiting_guest=None,send=AsyncMock())
        wire=asyncio.StreamReader()
        responses=[]
        def receive(data):
            if not responses:vis.pending=ch
            responses.append(json.loads(data))
        writer=SimpleNamespace(is_closing=lambda:False,write=receive,drain=AsyncMock())
        packet=dict(op='allow',id='fixture',minutes=17)
        if selection is not None:packet['tools']=selection
        invalid=[dict(packet,tools=x) for x in (None,{},['storage','storage'],['invalid'],[1])]
        invalid.extend([dict(packet,id='expired'),dict(packet,minutes=721)])
        for data in [dict(op='listen'),*invalid,packet,packet]:
            wire.feed_data(json.dumps(data).encode()+b'\n')
        wire.feed_eof()
        with patch.object(gateway,'channels',[ch]):
            await vis.panel(wire,writer,0)
        assert [r['ok'] for r in responses]==[True]+[False]*len(invalid)+[True,False]
        assert ch.tid_tools==tuple(selection if selection is not None else guest_policy.STANDARD)
        assert gateway.owns(ch) and now+17*60<=ch.visit_end<now+17*60+5
        assert guest_policy.enabled(ch,'storage')==('storage' in ch.tid_tools)
        assert gateway.detach(ch)


async def check():
    await check_reader()
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        store = AuthStore(root / "accounts.db")
        mail_file = root / "mail-fixture"
        mail_file.write_bytes(b"fixture")
        smtp = SmtpDelivery(host="smtp.example.org", sender="mail@example.org", password_file=mail_file)
        await smtp.start()
        with patch("guard_smtp.smtplib.SMTP_SSL") as transport:
            client = transport.return_value.__enter__.return_value
            client.send_message.return_value = {}
            await smtp.send_code("x" * 36, "owner_enroll", "test@example.org", "123456",
                                 "00000000-0000-4000-8000-000000000001")
            assert client.send_message.call_count == 1
            assert client.send_message.call_args.kwargs["to_addrs"] == ["test@example.org"]
        await smtp.close()
        assert not store.owner_exists()
        events = History(root / "events.db")
        events.write("Вход", source="192.0.2.1", note="Demo")
        events.write("Выход", source="192.0.2.1", note="Demo")
        rows = page(root / "events.db")
        assert [row[2] for row in rows] == ["Выход", "Вход", "Запуск"]
        config = GuardConfig("https://guard.example.org", "https://127.0.0.1", root)
        app = create_app(config, store)
        gateway = app[GATEWAY]
        gateway.physical.gateway = gateway
        await check_visits(gateway)
        users = []
        for uid, role in [(1, "owner"), (2, "guest"), (3, "guest"), (-1, "guest")]:
            principal = SimpleNamespace(user_id=uid, role=role, email="", username="test",
                                        auth_kind="physical_visit" if uid == -1 else "local")
            channel = SimpleNamespace(principal=principal, closing=False, socket=SimpleNamespace(closed=False),
                                      display_id=str(uid), source="192.0.2.1", authorized_at=time.monotonic())
            gateway.attach(channel)
            users.append(channel)
        assert len(gateway.controllers) == 4 and all(gateway.owns(ch) for ch in users)
        for ch in users:
            try:
                gateway.attach(ch)
            except AuthError:
                pass
            else:
                raise AssertionError("duplicate seat")
        latest = (await gateway.physical.local_session({"op": "sessions"}, 0))["session"]
        assert latest["total"] == 4 and latest["visit"]
        older = (await gateway.physical.local_session({"op": "sessions", "id": latest["id"], "step": 1}, 0))["session"]
        assert older["id"] == "3" and not older["visit"]
        assert gateway.detach(users[2]) and not gateway.owns(users[2])
        assert len(gateway.controllers) == 3 and gateway.owns(users[0])
        assert any(r.canonical == "/guard/channel" for r in app.router.resources())
        assert len(set(guest_policy.TOOLS)) == 12
        assert "storage" not in guest_policy.STANDARD
        mapping = guard_storage.map_request
        assert mapping("GET", "/exchange/api/files", "guest") is None
        assert mapping("GET", "/exchange/api/files", "guest", guest_read=True) == "/api/files"
        assert mapping("GET", "/exchange/api/explorer?trash=1", "guest", guest_read=True) is None
        assert mapping("POST", "/exchange/api/folders", "guest", guest_read=True) is None
        assert mapping("GET", "/exchange/api/windows/bundle", "guest", guest_read=True) is None
        assert guard_monitors.monitor_target("/guard/monitors/topology", "")[0] == "/topology"
        print("Guard · database, journal, channel, permissions and monitor route OK")


if __name__ == "__main__":
    asyncio.run(check())
