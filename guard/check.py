"""Guard offline assembly test. No ports, real accounts, secrets or input devices."""
import asyncio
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


async def check():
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
