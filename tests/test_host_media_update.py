"""Exercise file replacement, failures and rollback without stopping a real unit."""
from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import update_host_media as media


class OfflineUpdate(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        root=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(redirect_stdout(io.StringIO()))
        for name in ('UNIT','IMAGE','WATCHER','STAMP','BOOT'):
            stack.enter_context(patch.object(media,name,root/name))
        stack.enter_context(patch.object(media,'BACKUPS',root))
        if os.name=='nt':
            stack.enter_context(patch.object(media,'regular',lambda p,m: self.assertTrue(p.is_file())))
            # Windows cannot replace a read-only inode. Only on the simulated drive.
            def swap(tmp,dst,original=os.replace):
                if dst.exists():
                    os.chmod(dst,0o600)
                original(tmp,dst)
            stack.enter_context(patch.object(media.os,'replace',swap))
        self.ctl=stack.enter_context(patch.object(media,'ctl',return_value='42'))
        self.check=stack.enter_context(patch.object(media,'check_media'))
        self.status=stack.enter_context(patch.object(media,'status'))
        stack.enter_context(patch.object(media.time,'sleep'))
        self.file=root/'new.img'
        for file in [self.file,media.IMAGE,media.WATCHER]:
            file.write_bytes(file.name.encode()*32768)
            os.chmod(file,0o400)
        self.old=media.digest(media.IMAGE)
        self.new=media.digest(self.file)
        self.unit=b'ExecStart=/usr/bin/python3 -I -B -u '+bytes(media.WATCHER)+b' '+self.old.encode()+b' --watch boot\n'
        media.UNIT.write_bytes(self.unit)
        os.chmod(media.UNIT,0o644)

    def verify_old(self):
        self.assertEqual(media.UNIT.read_bytes(),self.unit)
        self.assertEqual(media.digest(media.IMAGE),self.old)

    def test_idle(self):
        media.upgrade(self.file,self.new)
        self.assertEqual(media.digest(media.IMAGE),self.new)
        self.assertIn(self.new.encode(),media.UNIT.read_bytes())
        backup,=media.BACKUPS.glob('tid-host-*')
        self.assertEqual(media.digest(backup/media.IMAGE.name),self.old)
        self.assertEqual((backup/media.UNIT.name).read_bytes(),self.unit)
        self.ctl.reset_mock()
        media.upgrade(self.file,self.new)
        self.ctl.assert_not_called()

    def test_mounted(self):
        self.check.side_effect=RuntimeError('busy')
        with self.assertRaisesRegex(RuntimeError,'busy'): media.upgrade(self.file,self.new)
        self.ctl.assert_not_called()
        self.verify_old()

    def test_bad_image(self):
        with self.assertRaisesRegex(RuntimeError,'unverified'): media.upgrade(self.file,'0'*64)
        self.ctl.assert_not_called()
        self.verify_old()

    def test_reconnected(self):
        self.check.side_effect=[None,RuntimeError('reconnect')]
        with self.assertRaisesRegex(RuntimeError,'reconnect'): media.upgrade(self.file,self.new)
        self.ctl.assert_called_with('start',media.UNIT.name)
        self.verify_old()

    def test_write_failure(self):
        def write(path,*args,real=media.replace):
            if path==media.UNIT: raise OSError('io')
            return real(path,*args)
        with patch.object(media,'replace',write), self.assertRaisesRegex(OSError,'io'):
            media.upgrade(self.file,self.new)
        self.verify_old()
        self.ctl.assert_called_with('start',media.UNIT.name)

    def test_failed_live_verification(self):
        self.status.side_effect=[None,None,RuntimeError('watcher failed'),None]
        with self.assertRaisesRegex(RuntimeError,'watcher failed'): media.upgrade(self.file,self.new)
        self.verify_old()
        self.status.assert_called_with(self.old)
        self.ctl.assert_called_with('start',media.UNIT.name)


if __name__=='__main__':unittest.main()

