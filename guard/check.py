"""Guard offline assembly test. No ports, real accounts, secrets or input devices."""
import asyncio
from pathlib import Path
import tempfile

from guard_gateway import GuardConfig, create_app
from guard_auth import AuthStore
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
        assert not store.owner_exists()
        events = History(root / "events.db")
        events.write("Вход", source="192.0.2.1", note="Demo")
        events.write("Выход", source="192.0.2.1", note="Demo")
        rows = page(root / "events.db")
        assert [row[2] for row in rows] == ["Выход", "Вход", "Запуск"]
        config = GuardConfig("https://guard.example.org", "https://127.0.0.1", root)
        app = create_app(config, store)
        assert any(r.canonical == "/guard/channel" for r in app.router.resources())
        assert len(set(guest_policy.TOOLS)) == 12
        assert guard_monitors.monitor_target("/guard/monitors/topology", "")[0] == "/topology"
        print("Guard · database, journal, channel, permissions and monitor route OK")


if __name__ == "__main__":
    asyncio.run(check())
