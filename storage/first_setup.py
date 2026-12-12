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
    auth = Auth(store.meta)
    if password is not None:
        auth.set_password("owner", password)
    auth.provision_token("Guard", out / "exchange-owner", "owner")
    windows = WindowsSetup(store, VolumeRegistry(store).hosts, root / "s3.json")
    with ZipFile(BytesIO(windows.bundle())) as package:
        profile = package.read("Windows-connection.json")
    pairing = secrets.token_urlsafe(48).encode("ascii")
    (out / "monitor-token").write_bytes(pairing)
    with ZipFile(out / "Windows-Setup-private.zip", "x", ZIP_DEFLATED) as result:
        with ZipFile(setup) as sources:
            for name in sources.namelist():
                result.writestr(name, sources.read(name))
        result.writestr("Windows-connection.json", profile)
        result.writestr("monitor-pairing.token", pairing)


if __name__ == "__main__":
    import getpass
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("setup", type=Path)
    args = parser.parse_args()
    secret = getpass.getpass("Новый пароль владельца Storage (owner) → ")
    if len(secret) < 16 or secret != getpass.getpass("Повторите пароль Storage → "):
        raise SystemExit("Нужны два одинаковых пароля от 16 символов.")
    initialize(args.root, args.setup, args.root / "first", secret)
