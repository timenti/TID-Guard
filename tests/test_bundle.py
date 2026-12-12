import hashlib
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import bundle


class ReleaseTests(unittest.TestCase):
    def test_components(self):
        data = bundle.sources()
        settings = bundle.parameters("storage.example.org", "192.168.56.1", "192.168.56.2")
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / 'new'
            bundle.build(data, settings, target)
            with tarfile.open(target / 'NanoKVM-components.tar.xz') as tar:
                def read(name):
                    return tar.extractfile("TID-Guard/" + name).read()
                for name in data:
                    if name.startswith('guard/web/'):
                        self.assertEqual(read(name), data[name])
                self.assertIn(b'storage.example.org', read('storage/exchange_windows.py'))
                self.assertIn(b'192.168.56.2', read('storage/exchange_windows.py'))
                self.assertEqual(read('guard/monitor-network.conf'),
                                 b'NANOKVM_MONITOR_AGENT_IP=192.168.56.2\nTID_MONITOR_USB_CIDR=192.168.56.0/24\n')
                for name in ('guard/panel/main.py', 'guard/panel/apps/Guests/main.py',
                             'guard/panel/apps/Sessions/main.py', 'guard/panel/apps/Guard/main.py'):
                    self.assertTrue(read(name))
            with zipfile.ZipFile(target / 'NanoKVM-Windows-Setup.zip') as win:
                self.assertIn("Setup.cmd", win.namelist())
                self.assertIn("Storage/HostBridge.cs", win.namelist())
                self.assertNotIn("Check.cmd", win.namelist())
                for name in win.namelist():
                    self.assertTrue(name.endswith(('.ps1', '.cmd', '.cs', '.txt')))
                    for token in settings:
                        self.assertNotIn(token, win.read(name))
                self.assertIn(b'192.168.56.1', win.read("Install-WindowsPortable.ps1"))
            for line in (target / 'SHA256SUMS').read_text().splitlines():
                digest, name = line.split('  ')
                self.assertEqual(digest, hashlib.sha256((target / name).read_bytes()).hexdigest())

    def test_reject_bad_network(self):
        for domain, pc in [('abc/abc', '192.168.56.2'), ('host.example.org', '192.168.56.1'),
                           ('host.example.org', '192.168.57.2'), ('host.example.org', '192.168.56.255')]:
            with self.assertRaises(ValueError):
                bundle.parameters(domain, '192.168.56.1', pc)

    def test_browser_assets(self):
        data = bundle.sources()
        root = 'guard/web/assets/'
        for name, raw in data.items():
            if name.startswith(root) and name.endswith('.js'):
                for ref in re.findall(rb"""['"]\./([\w.-]+\.(?:js|css))['"]""", raw):
                    self.assertIn(root + ref.decode(), data)
        self.assertIn(root + "tid-shell.js", data)
        self.assertTrue(any("login-" in n and b"tid-shell.js" in b for n, b in data.items()))
        self.assertEqual(data['guard/guard_history.py'], data['guard/panel/guard_history.py'])

    @unittest.skipUnless(sys.platform == "linux", "Storage runs on Linux")
    def test_storage_roundtrip(self):
        from io import BytesIO
        sys.path.insert(0, str(bundle.ROOT / 'storage'))
        from exchange_tree import TreeExchange
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'storage'
            store = TreeExchange(root, reserve_bytes=0)
            body = b"TID Guard\n" * 2048
            checksum = hashlib.sha256(body).hexdigest()
            obj = store.begin('test', 'one', 'test.txt', len(body), checksum)['id']
            store.append('test', obj, 0, BytesIO(body[:512]), 512)
            store = TreeExchange(root, reserve_bytes=0)
            offset = store.status('test', obj)['offset']
            self.assertEqual(offset, 512)
            store.append('test', obj, offset, BytesIO(body[offset:]), len(body) - offset)
            self.assertEqual(store.commit('test', obj)['state'], 'committed')
            self.assertEqual(b''.join(store.iter_download(object_id=obj)), body)
            store.manage('delete', obj, request_id='trash')
            self.assertEqual(store.list_files(), [])
            store.manage('restore', obj, request_id='restore', new_name='test.txt')
            self.assertEqual(b''.join(store.iter_download(object_id=obj)), body)
