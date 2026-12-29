import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import bundle


class ReleaseTests(unittest.TestCase):
    def test_inconsistent_component_copies_rejected(self):
        complete=bundle.sources()
        for key in ('guard/panel/guard_history.py','storage/windows/HostBridge.cs'):
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,'Mismatched component pair'):
                bundle.check_runtime({**complete,key:complete[key]+b' '})

    def test_incomplete_runtime_rejected(self):
        complete=bundle.sources()
        for name in ('guard/panel/art/tid24.png','server/pc_console_v5.py',
                     'guard/panel/keyboard_ui.py','windows/TidClipboard.cs'):
            with self.subTest(name=name):
                copy=complete.copy()
                del copy[name]
                with self.assertRaisesRegex(ValueError,'Missing runtime dependency'):
                    bundle.check_runtime(copy)

    def test_desktop_monitors(self):
        root=Path(__file__).resolve().parents[1]
        js=(root/'guard/monitor-menu.js').read_text('utf8').strip()
        desktop=(root/'guard/web/assets/desktop-DDd5J7BG.js').read_text('utf8')
        self.assertEqual(desktop.count('function TimentiDesktopMonitors('),1)
        self.assertIn(js,desktop)
        if shutil.which('node'):
            subprocess.run(['node','tests/monitor-menu.cjs'],cwd=root,check=True,timeout=12)

    def test_components(self):
        data = bundle.sources()
        settings = bundle.parameters("storage.example.org", "192.168.56.1", "192.168.56.2")
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / 'new'
            bundle.build(data, settings, target)
            # The installer and the standalone build must produce the same archive.
            second = Path(d) / 'repeat.zip'
            bundle.windows_zip(second, bundle.components(data, settings)[1])
            self.assertEqual(second.read_bytes(), (target / 'NanoKVM-Windows-Setup.zip').read_bytes())
            with self.assertRaises(FileExistsError):
                bundle.windows_zip(second, {})
            client = Path(d) / 'remote.zip'
            bundle.remote_zip(client)
            with zipfile.ZipFile(client) as remote:
                self.assertIsNone(remote.testzip())
                self.assertEqual(remote.read('TIDDrive.cs'), data['windows/TIDDrive.cs'])
                self.assertNotIn('TIDHost.cs', remote.namelist())
                self.assertTrue(all(i.date_time == (1980,1,1,0,0,0) for i in remote.infolist()))
                self.assertTrue(all(i.compress_type == zipfile.ZIP_DEFLATED for i in remote.infolist()))
            with tarfile.open(target / 'NanoKVM-components.tar.xz') as tar:
                def read(name):
                    return tar.extractfile("TID-Guard/" + name).read()
                for name, content in bundle.unified(data, b'kvm.example.org').items():
                    if name.startswith('guard/'):
                        self.assertEqual(read(name), content)
                self.assertEqual(read('guard/panel/apps/Guard/editor.py'),
                                 data['guard/portable/ui/apps/Guard/editor.py'])
                self.assertIn(b'/guard/portable', read('guard/guard_gateway.py'))
                self.assertIn(b'kvm.example.org', read('guard/lib/latency.py'))
                self.assertIn(b'kvm.example.org', read('guard/lib/portable.py'))
                self.assertFalse(any('/guard/portable/' in x.name for x in tar))
                self.assertIn(b'./assets/kvm.ico', read('guard/web/index.html'))
                device_bridge = read('storage/windows/HostBridge.cs')
                self.assertIn(b'storage.example.org', read('storage/exchange_windows.py'))
                self.assertIn(b'192.168.56.2', read('storage/exchange_windows.py'))
                self.assertEqual(read('guard/monitor-network.conf'),
                                 b'NANOKVM_MONITOR_AGENT_IP=192.168.56.2\nTID_MONITOR_USB_CIDR=192.168.56.0/24\n')
                for name in ('guard/panel/main.py', 'guard/panel/apps/Guests/main.py',
                             'guard/panel/apps/Sessions/main.py', 'guard/panel/apps/Guard/main.py'):
                    self.assertTrue(read(name))
            with zipfile.ZipFile(target / 'NanoKVM-Windows-Setup.zip') as win:
                self.assertIn("Setup.cmd", win.namelist())
                self.assertEqual(win.read("Storage/HostBridge.cs"), device_bridge)
                self.assertNotIn("Check.cmd", win.namelist())
                for name in win.namelist():
                    if name in ('Housing.png','Drive.ico','drive-model.js'):
                        self.assertEqual(win.read(name), (bundle.ROOT / 'windows' / name).read_bytes())
                    else:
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

    def test_guest_storage_download_routes(self):
        sys.path.insert(0, str(bundle.ROOT / 'guard'))
        from guard_storage import map_request
        management = '/exchange/api/s3/policy'
        self.assertIsNone(map_request('POST', management, 'guest', guest_files=True))
        self.assertIsNone(map_request('POST', management, 'owner'))
        self.assertIsNone(map_request('POST','/exchange/api/guard/devices','owner'))
        self.assertEqual(map_request('POST','/exchange/api/devices','owner'),'/api/devices')
        self.assertIsNone(map_request('GET', '/exchange/api/guard/audit', 'owner'))
        for volume in ('builtin', 'sd'):
            request = f"/api/volumes/{volume}/files/{'b' * 32}/download?volume_generation={'a' * 32}"
            for method in ('GET', 'HEAD'):
                target = '/exchange' + request
                self.assertEqual(map_request(method, target, 'guest', guest_files=True), request)
                self.assertEqual(map_request(method, target, 'guest', guest_read=True), request)
                self.assertIsNone(map_request(method, target, 'guest'))

    @unittest.skipUnless(sys.platform == 'linux', 'Guard runs on Linux')
    def test_file_history(self):
        sys.path.insert(0,str(bundle.ROOT / 'guard'))
        import guard_history
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'events.db'
            rows = [[1,1800000000,'s3_ok'],[2,1800000001,'mode_read'],[3,1800000002,'share_ok']]
            for _ in range(2):
                log = guard_history.History(path)
                log.import_files(rows)
            kinds = [r[2] for r in guard_history.page(path)]
            self.assertEqual(kinds.count('S3'),2)
            self.assertEqual(kinds.count('Storage'),1)

    @unittest.skipUnless(sys.platform == "linux", "Storage runs on Linux")
    def test_confirmed_replace_keeps_old_until_commit(self):
        from io import BytesIO
        sys.path.insert(0,str(bundle.ROOT / 'storage'))
        from exchange_tree import TreeExchange
        from exchange_core import ExchangeError
        with tempfile.TemporaryDirectory() as d:
            store=TreeExchange(Path(d)/'storage', reserve_bytes=0)
            def begin(name,raw,previous=None):
                return store.begin_path('test',name,'report',len(raw),hashlib.sha256(raw).hexdigest(),
                                        replace_id=previous)['id']
            old=begin('first',b'one')
            store.append('test',old,0,BytesIO(b'one'),3)
            store.commit('test',old)
            with self.assertRaises(ExchangeError):begin('duplicate',b'two')
            new=begin('next',b'two',old)
            store.append('test',new,0,BytesIO(b'two'),3)
            self.assertEqual((store.ready/'report').read_bytes(),b'one')
            store.commit('test',new)
            self.assertEqual((store.ready/'report').read_bytes(),b'two')
            with self.assertRaises(ExchangeError):begin('stale',b'three',old)

    @unittest.skipUnless(sys.platform == "linux", "Storage runs on Linux")
    def test_storage_device_renumbering(self):
        from io import BytesIO
        import os
        sys.path.insert(0, str(bundle.ROOT / 'storage'))
        from exchange_tree import TreeExchange
        from exchange_core import ExchangeError
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'storage'
            store = TreeExchange(root, reserve_bytes=0)
            body = b"abc" * 400000
            checksum = hashlib.sha256(body).hexdigest()
            def publish(name):
                oid = store.begin_path('test', name.replace('/', '-'), name, len(body), checksum)['id']
                store.append('test', oid, 0, BytesIO(body), len(body))
                store.commit('test', oid)
                return oid
            good, changed, wrong_link, wrong_ino, trash = [
                publish(name) for name in ('nested/good', 'changed', 'link', 'inode', 'trash')]
            store.manage('delete', trash, request_id='discard')
            with store._locked() as db:
                db.execute("UPDATE objects SET dev=dev+32")
                db.execute("UPDATE objects SET ino=ino+1 WHERE id=?", (wrong_ino,))
                db.commit()
            path = store.objects / changed
            old = path.stat()
            path.chmod(0o640)
            path.write_bytes(b'X' * len(body))
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
            path.chmod(0o440)
            (store.ready / 'link').unlink()
            (store.ready / 'link').symlink_to(store.objects / wrong_link)
            store = TreeExchange(root, reserve_bytes=0)
            self.assertEqual(b''.join(store.iter_download(object_id=good)), body)
            self.assertEqual(b''.join(store.iter_download(object_id=good, start=1, end=5)), body[1:5])
            self.assertEqual(store._recover_device_numbers(), 0)
            for oid in (changed, wrong_link, wrong_ino):
                with self.assertRaises(ExchangeError) as error:
                    list(store.iter_download(object_id=oid))
                self.assertEqual(error.exception.code, 'file_changed')
            with self.assertRaises(ExchangeError):
                list(store.iter_download(object_id=trash))
            store.manage('restore', trash, request_id='restore', new_name='restored')
            self.assertEqual(b''.join(store.iter_download(object_id=trash)), body)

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
