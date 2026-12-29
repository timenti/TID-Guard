"""Release contents and scope checks. No code from an archive is imported."""
import io
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import bundle
import check_release_catalogue as gate


class Catalogue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=bundle.sources()
        cls.device=bundle.components(cls.data,bundle.parameters(
            'storage.example.test','192.168.56.1','192.168.56.2'))[0]

    def test_exact(self):
        self.assertEqual(gate.check(self.device), dict(total=48,profiles=45,native=6,
                         extension=42,service_only=3,public_catalogue='MATCH'))

    @unittest.skipUnless(sys.platform == "linux","Linux MCP dependencies")
    def test_isolated_mcp_installer_imports(self):
        names, = re.findall(rb"^for module in ([a-z0-9_ -]+); do$",self.device["install.sh"],re.M)
        with tempfile.TemporaryDirectory() as td:
            for name in names.decode("ascii").split():
                (Path(td)/(name+".py")).write_bytes(self.device["server/"+name+".py"])
            assets=Path(td)/'windows-jobs'
            assets.mkdir()
            for name in gate.JOB_ASSETS:
                (assets/(name+'.ps1')).write_bytes(self.device['server/windows-jobs/'+name+'.ps1'])
            subprocess.run([sys.executable,"-IB","-c",
                "import sys; sys.path.insert(0,sys.argv[1]); import start,mcp_extra; "
                "assert mcp_extra.PC_INTERNAL is not None; "
                "assert len(list(mcp_extra.nanokvm_windows_jobs.ASSETS.glob('*.ps1')))==4; "
                "assert len(mcp_extra.EXTRA)==len(mcp_extra.TOOLS)==42",td],
                cwd=td,check=True,timeout=30)

    def test_removed_full_service_inputs(self):
        for path in (['server/'+n+'.py' for n in gate.BOARD_MODULES]+
                     ['server/windows-jobs/'+n+'.ps1' for n in gate.JOB_ASSETS]):
            with self.subTest(path=path),self.assertRaises(ValueError):
                copy=dict(self.device)
                del copy[path]
                gate.check(copy)

    def test_board_payload(self):
        import hashlib, json, zipfile
        deps=json.loads(self.device['guard/lib/base-deps.json'])
        self.assertEqual(len(deps),4)
        for name,value in deps.items():
            self.assertEqual(value,hashlib.sha256(self.device['guard/panel/'+name]).hexdigest())
        with zipfile.ZipFile(io.BytesIO(self.device['usr/switch.zip'])) as z:
            self.assertEqual(z.namelist(),['__main__.py','isolation.py','usr_agent.py','usr_io.py'])
            for name in z.namelist():
                key=('guard/panel/' if name=='isolation.py' else 'guard/usr/')+name
                self.assertEqual(z.read(name),self.data[key])
        self.assertIn(b'guardPickerRequest', self.device['guard/web/assets/index-DeY1pHKK.js'])
        self.assertIn(b'TimentiRtcScreen', self.device['guard/web/assets/desktop-DDd5J7BG.js'])
        self.assertIn(b'lang="ru"', self.device['guard/web/index.html'])

    def test_dependency_bundle_is_pinned(self):
        import board_dependencies
        pins=board_dependencies.digests(self.data)
        self.assertEqual(len(pins),9)
        self.assertEqual(sum(name.startswith('guard/lib/') for name in pins),2)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve()
            for name in pins:
                (p/Path(name).name).write_bytes(b'unverified fixture')
            with self.assertRaisesRegex(ValueError,'Checksum mismatch'):
                board_dependencies.build(p,p/'deps.zip')
            self.assertFalse((p/'deps.zip').exists())

    @unittest.skipUnless(sys.platform == "linux","Linux interlock")
    def test_storage_marker_stops_usb_reset(self):
        from unittest.mock import patch
        import nanokvm_control as control
        with tempfile.TemporaryDirectory() as td, patch.object(control,'STATE',Path(td)):
            control._exchange_reset_clear()
            (Path(td)/control.EXCHANGE_MARKER_NAME).write_text('{}')
            with self.assertRaises(ValueError):
                control._exchange_reset_clear()

    def test_names_and_groups(self):
        for name, old, new in [
            ('install.sh',b' monitor_view ',b' '),
            ('server/mcp_extra.py',b'tool("windows_job_finish"',b'tool("other_job_finish"'),
            ('server/mcp_extra.py',b'tool("pc_unlock_result"',b'tool("pc_unlock"'),
            ('server/nanokvm_observer.py',b'_tool("observe"',b'_tool("see"'),
            ('server/start.py',b'PC_UNLOCK = {',b'PC_UNLOCK = {"file_list",'),
            ('docs/TOOLS.md',b'| --pc-unlock |',b'| desktop |'),
            ('docs/TOOLS.md',b'file_write',b'file_read'),
            ('docs/mcp-catalogue.json',b'pc_unlock_result',b'pc_unlock'),
        ]:
            with self.subTest(file=name, value=old):
                self.assertIn(old,self.data[name])
                modified=self.data[name].replace(old,new,1)
                with self.assertRaises(ValueError):
                    gate.check({**self.data,name:modified})

    def test_unsafe_input(self):
        for path, body in [('guard/device.pem',b'test'),('guard/.env',b'test'),
                           ('guard/test.py',b'-----BEGIN '+b'PRIVATE KEY-----')]:
            with self.subTest(path=path),self.assertRaises(ValueError):
                gate.check({**self.data,path:body})

    def test_archive_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'bundle.tar'
            for kind in ['duplicate','link','unknown','missing','changed','valid']:
                with self.subTest(kind=kind):
                    with tarfile.open(path,'w') as archive:
                        def add(name,body):
                            member=tarfile.TarInfo('TID-Guard/'+name)
                            member.size=len(body)
                            archive.addfile(member,io.BytesIO(body))
                        for name,body in self.device.items():
                            if name=='guard/web/assets/kvm.ico':
                                if kind=='missing':
                                    continue
                                if kind=='changed':
                                    body=body+b'x'
                            add(name,body)
                        if kind=='duplicate':
                            add('server/start.py',b'pass')
                        if kind=='link':
                            member=tarfile.TarInfo('TID-Guard/link')
                            member.type=tarfile.SYMTYPE
                            member.linkname='server/start.py'
                            archive.addfile(member)
                        if kind=='unknown':
                            add('guard/other.txt',b'test')
                    if kind=='valid':
                        self.assertEqual(gate.inspect(path)['total'],48)
                    else:
                        with self.assertRaises(ValueError):
                            gate.inspect(path,self.device)
