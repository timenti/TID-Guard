import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import bundle
import compare_install


class Consistency(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        src=bundle.sources()
        self.device,self.win=bundle.components(src,bundle.parameters(
            "storage.example.org","192.168.56.1","192.168.56.2"))
        for k,v in self.device.items():
            f=self.root/k
            f.parent.mkdir(parents=True,exist_ok=True)
            f.write_bytes(v)
        with zipfile.ZipFile(self.root/"Windows-Setup.zip","x") as z:
            for k,v in self.win.items():
                z.writestr(k,v)

    def verify(self):
        return compare_install.compare(self.root, bundle.MANIFEST)

    def test_device_drift(self):
        self.assertEqual(self.verify(), (len(self.device)-1,len(self.win)))
        (self.root/"guard/panel/activity.py").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.verify()

    def test_unexpected_pairing(self):
        with zipfile.ZipFile(self.root/"Windows-Setup.zip","a") as z:
            z.writestr("profile.json",b"{}")
        with self.assertRaises(ValueError):
            self.verify()

    def test_manifest_cannot_list_unrelated_files(self):
        with (self.root/"INSTALLED.sha256").open("a") as f:
            f.write("0"*64+"  ../unexpected\n")
        with self.assertRaises(ValueError):
            self.verify()

    def test_one_version(self):
        with self.assertRaises(ValueError):
            bundle.version({"windows/Release.txt":b"1.0.0\n#"})
        bundle.remote_zip(self.root/"drive.zip")
        with zipfile.ZipFile(self.root/"drive.zip") as drive:
            self.assertEqual(drive.read("Release.txt").strip(), self.device["RELEASE"].strip())
            for n in drive.namelist():
                if n.startswith("Storage/"):
                    # The generic client has no site address until paired.
                    site=drive.read(n).replace(b'storage.example.invalid',b'storage.example.org')
                    self.assertEqual(site, self.win[n])
