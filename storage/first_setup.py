"""Initialize a new, empty Storage instance, with no network or disk discovery."""
import argparse
from io import BytesIO
from pathlib import Path
import os
import secrets
from zipfile import ZipFile, ZIP_DEFLATED

from exchange_auth import Auth
from exchange_tree import TreeExchange
from exchange_volumes import VolumeRegistry
from exchange_windows import WindowsSetup


def initialize(root, setup, out, password=None):
    if (root / "metadata").exists() or out.exists():
        raise FileExistsError("First setup only. Refusing to export an existing profile.")
    os.umask(0o077)
    out.mkdir(mode=0o700)
    store = TreeExchange(root, reserve_bytes=0)
    from guard_devices import Devices
    with Devices(store).db() as db:
        db.execute("UPDATE settings SET value=0 WHERE key='legacy'")
    auth = Auth(store.meta)
    if password is not None:
        auth.set_password("owner", password)
    grant = auth.provision_token("Guard", out / "exchange-owner", "owner")
    (store.meta / "guard-token.id").write_text(grant["token_id"], encoding="ascii")
    windows = WindowsSetup(store, VolumeRegistry(store).hosts, root / "s3.json")
    with ZipFile(BytesIO(windows.bundle())) as package:
        profile = package.read("Windows-connection.json")
        offline = {name: package.read(name) for name in package.namelist() if name.startswith('packages/')}
    pairing = secrets.token_urlsafe(48).encode("ascii")
    (out / "monitor-token").write_bytes(pairing)
    with ZipFile(out / "Windows-Setup-private.zip", "x", ZIP_DEFLATED) as result:
        with ZipFile(setup) as sources:
            for name in sources.namelist():
                result.writestr(name, sources.read(name))
        result.writestr("Windows-connection.json", profile)
        for name, content in offline.items():
            result.writestr("Storage/" + name, content)
        result.writestr("monitor-pairing.token", pairing)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("setup", type=Path)
    args = parser.parse_args()
    initialize(args.root, args.setup, args.root / "first")
