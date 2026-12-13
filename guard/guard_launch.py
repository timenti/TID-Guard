"""Isolated local KVM production launcher. No local bootstrap-key generation."""
from urllib.parse import urlsplit
import argparse
import json
import os
from pathlib import Path
import stat

from aiohttp import web
from guard_auth import AuthStore
from guard_gateway import GuardConfig, create_app, GATEWAY
import guard_history
from guard_mail import MailClient
from guard_smtp import SmtpDelivery


def read_private_credential(name, maximum=8192):
    root = os.environ.get('CREDENTIALS_DIRECTORY')
    if not root:
        raise ValueError('systemd credentials missing')
    path = Path(root) / name
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum or info.st_mode & 0o022:
            raise ValueError('Invalid systemd credential')
        data = os.read(fd, maximum + 1)
        if len(data) > maximum:
            raise ValueError('Oversized systemd credential')
        return path, data
    finally:
        os.close(fd)


def load_config(path):
    info = Path(path).stat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
        raise ValueError('Configuration must not be writable by other users')
    raw = json.loads(Path(path).read_text())
    host = raw.pop('bind_host', '127.0.0.1')
    port = raw.pop('bind_port', 28700)
    database = raw.pop('auth_db', '/var/lib/timenti-session-guard/auth.sqlite3')
    smtp = raw.pop('smtp', None)
    if host != '127.0.0.1' or type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('Guard binds a loopback high port only')
    if smtp is not None:
        path, _ = read_private_credential('smtp-password')
        mail = SmtpDelivery(password_file=path, **smtp)
    else:
        device_id = raw.pop('mail_device_id')
        key_path, key = read_private_credential('mail-bridge')
        if b'PRIVATE KEY' not in key:
            raise ValueError('RSA private-key credential missing')
        mail = MailClient(device_id, key_path)
    if raw.get('exchange_base'):
        _, credential = read_private_credential('exchange-owner', 4096)
        token = json.loads(credential)['token']
        if not isinstance(token, str) or not 24 <= len(token) <= 256 or any(c.isspace() for c in token):
            raise ValueError('Invalid machine credential')
        raw['exchange_headers'] = {'Host': urlsplit(raw['origin']).netloc, 'Authorization': 'Bearer ' + token}
    raw.setdefault('approval_socket', '/run/timenti-session-guard/approval.sock')
    return host, port, AuthStore(database), GuardConfig(**raw), mail


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    host, port, auth, config, mail = load_config(args.config)
    application = create_app(config, auth, mail)
    if os.environ.get("TID_WINDOWS_READER") == "1":
        from guard_reader import service
        application.cleanup_ctx.append(service)
    application[GATEWAY].history = guard_history.History(auth.path.parent / "tid-events.sqlite")
    web.run_app(application, host=host, port=port,
                access_log=None, print=lambda _: None, shutdown_timeout=10)


if __name__ == '__main__':
    main()
