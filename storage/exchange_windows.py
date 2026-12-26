"""Owner-only, repeatable Windows pairing package for the existing KVM.

Public installer sources are bundled with one private connection profile only
after authenticated owner + CSRF checks in exchange_server. A repeated download
reuses the pairing; it does not rotate credentials or create a second device.
"""
import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import tempfile
import time
import zipfile

from exchange_core import fail, open_regular, syncdir
from exchange_host import load_hosts
from exchange_s3 import owner_config

FILES = ('Connect-Windows.cmd', 'Install-PortableKVM.ps1', 'PortableKVM.Common.ps1',
         'PortableKVM.Mount.ps1', 'Start-PortableKVM.ps1', 'Uninstall-PortableKVM.ps1',
         'HostBridge.cs', 'StorageApp.cs', 'Build-StorageApp.ps1')
DEPENDENCIES = {
    'rclone': {'url': 'https://github.com/rclone/rclone/releases/download/v1.76.0/rclone-v1.76.0-windows-amd64.zip',
               'version': '1.76.0', 'sha256': '8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc'},
    'winfsp': {'url': 'https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi',
               'version': '2.2.26323', 'sha256': '36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19'},
}


class WindowsSetup:
    def __init__(self, store, connections, s3_config_path, *, source=None, usb_kvm_ipv4='__USB_KVM__', usb_host_ipv4='__USB_WINDOWS__'):
        self.store, self.connections, self.s3_config_path = store, connections, s3_config_path
        self.source = Path(source or Path(__file__).with_name('windows'))
        self.shared = self.source
        # A source checkout keeps a single copy. Installed appliances carry
        # the same reviewed files next to their local Storage launcher.
        checkout = Path(__file__).resolve().parents[1]
        if source is None and (checkout / 'tools/bundle.py').is_file() and (checkout / 'windows/Storage').is_dir():
            self.shared = checkout / 'windows/Storage'
        self.usb_kvm_ipv4, self.usb_host_ipv4 = usb_kvm_ipv4, usb_host_ipv4

    def _part(self, name):
        return (self.source if name == 'Connect-Windows.cmd' else self.shared) / name

    def ready(self):
        return all(self._part(name).is_file() and not self._part(name).is_symlink() for name in FILES)

    def status(self):
        result = self.connections.status()
        result.update(download_ready=self.ready() and bool(owner_config(self.s3_config_path).get('configured')),
                      reason='', copy_by_default=True)
        return result

    def _certificate(self, host_id):
        with tempfile.TemporaryDirectory(prefix='win-pair-', dir=self.store.meta) as directory:
            key, cert, pfx = [str(Path(directory) / name) for name in ('key.pem', 'cert.pem', 'pair.pfx')]
            password = secrets.token_urlsafe(32)
            def execute(args, input=None):
                result = subprocess.run(['/usr/bin/openssl'] + args, input=input, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=30, check=False)
                if result.returncode:
                    fail('unavailable', 'Не удалось создать защищённое подключение Windows')
                return result.stdout
            execute(['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '3650', '-sha256',
                     '-subj', '/CN=Portable KVM USB ' + host_id, '-keyout', key, '-out', cert,
                     '-addext', 'subjectAltName=IP:' + self.usb_host_ipv4])
            # Legacy PBE is necessary for the Windows .NET Framework importer;
            # the bundle is transferred over TLS and stored with DPAPI CurrentUser.
            execute(['pkcs12', '-export', '-inkey', key, '-in', cert, '-out', pfx,
                     '-keypbe', 'PBE-SHA1-3DES', '-certpbe', 'PBE-SHA1-3DES', '-macalg', 'sha1',
                     '-passout', 'stdin'], (password + '\n').encode())
            der = execute(['x509', '-in', cert, '-outform', 'DER'])
            return {'tls_pfx_base64': base64.b64encode(Path(pfx).read_bytes()).decode(),
                    'tls_pfx_password': password, 'tls_certificate_sha256': hashlib.sha256(der).hexdigest()}

    def _profile(self):
        lock_path = self.store.meta / 'windows-pairing.lock'
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            rows = load_hosts(self.connections.path)
            if rows:
                # The present device has one physical attached host; additional
                # KVM profiles are combined by the Windows connector separately.
                return dict(rows[0])
            host_id = secrets.token_hex(16)
            row = {'host_id': host_id, 'host_label': 'Windows PC', 'usb_kvm_ipv4': self.usb_kvm_ipv4,
                   'usb_host_ipv4': self.usb_host_ipv4, 'port': 28507,
                   'username': 'kvm-' + host_id[:12], 'password': secrets.token_urlsafe(48),
                   'export_auto': True, 'export_optional': True, 'created_at': time.time(),
                   **self._certificate(host_id)}
            target = self.connections.path
            temporary = target.with_name(target.name + '.new-' + secrets.token_hex(8))
            write = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(write, 'wb') as stream:
                    stream.write(json.dumps({'schema': 1, 'hosts': [row]}, ensure_ascii=True).encode())
                    stream.flush(); os.fsync(stream.fileno())
                os.replace(temporary, target); syncdir(target.parent)
            finally:
                temporary.unlink(missing_ok=True)
            return row
        finally:
            os.close(fd)

    def bundle(self):
        if not self.ready():
            fail('unavailable', 'Пакет подключения Windows ещё не установлен')
        s3 = owner_config(self.s3_config_path)
        if not s3.get('configured'):
            fail('unavailable', 'S3 ещё не настроен')
        host = self._profile()
        device_id = hashlib.sha256(s3['endpoint'].encode()).hexdigest()[:32]
        profile = {'schema': 1, 'device_id': device_id, 'label': 'Portable KVM',
                   'storage_origin': 'https://storage.example.invalid',
                   'host': host, 'dependencies': DEPENDENCIES}
        cert=os.environ.get('TID_USB_DRIVE_CERT')
        if cert:
            der=ssl.PEM_cert_to_DER_cert(Path(cert).read_text('ascii'))
            profile['usb_drive']={'certificate':base64.b64encode(der).decode('ascii'),'region':s3['region']}
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name in FILES:
                raw = self._part(name).read_bytes()
                if name.endswith('.ps1') and not raw.startswith(b'\xef\xbb\xbf'):
                    raw = b'\xef\xbb\xbf' + raw
                archive.writestr(name, raw)
            if cert:
                for dep,spec in DEPENDENCIES.items():
                    filename=dep+'-'+spec['sha256'][:16]+Path(spec['url']).suffix
                    package=self.source/'packages'/filename
                    if package.is_file() and not package.is_symlink() and package.stat().st_size<=48*1024**2:
                        raw=package.read_bytes()
                        if hashlib.sha256(raw).hexdigest()!=spec['sha256']:
                            fail('unavailable','Повреждён пакет Windows')
                        archive.writestr('packages/'+filename,raw,compress_type=zipfile.ZIP_STORED)
            archive.writestr('Windows-connection.json', json.dumps(profile, ensure_ascii=False, indent=2).encode('utf-8-sig'))
            archive.writestr('Start.cmd', b'@echo off\r\ncall "%~dp0Connect-Windows.cmd" "%~dp0Windows-connection.json"\r\n')
            archive.writestr('README.txt', (
                'KVM Storage for Windows\r\n\r\n'
                '1. Extract this ZIP into a local folder.\r\n'
                '2. Run Start.cmd as your ordinary Windows user.\r\n'
                '3. Approve Windows UAC for the USB-only firewall rule.\r\n'
                + ('4. Compare the code on the PC and the KVM. Swipe once on the KVM for the USB drive.\r\n\r\n'
                   if cert else '4. Open Storage in Guard. This USB profile does not mount a drive.\r\n\r\n') +
                'No VPN, subscription or separate server is needed. The connection profile is private.\r\n'
                'The installer consumes its extracted profile after protecting the credentials with Windows DPAPI.\r\n'
                'Keep the original ZIP private or remove it when setup is complete.\r\n'
                'With the KVM USB network attached, ready local disks explicitly included by setup are shared\r\n'
                'under the signed-in user permissions. For a remote laptop use the separate device pairing option.\r\n'
                'Drag/drop copies by default. Existing destination files are not silently replaced.\r\n'
            ).encode())
        return output.getvalue()
