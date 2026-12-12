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
