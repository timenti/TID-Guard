"""Passive transfer tests using temporary files. No USB or network."""
from contextlib import nullcontext
import errno
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock


class Catalogue(unittest.TestCase):
    def setUp(self):
        src=Path(__file__).resolve().parents[1]/'server/nanokvm_transfer.py'
        spec=importlib.util.spec_from_file_location('fixture_transfers',src)
        self.t=t=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,nanokvm_control=SimpleNamespace(storage_activity=nullcontext)):
            spec.loader.exec_module(t)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t.FILES=Path(tmp.name)/'active'
        t.ARCHIVE=Path(tmp.name)/'archive'
        t.FILES.mkdir()
        t.ARCHIVE.mkdir()
        t.sync_directory=Mock()
        if os.name=='nt':
            t.os=SimpleNamespace(**vars(os))
            t.os.fchmod=Mock()
            t.os.O_NOFOLLOW=t.os.O_NONBLOCK=0
            t.os.open=lambda p,f:os.open(p,f|os.O_BINARY)
        self.name={'name':'note.bin'}
        self.source=t.FILES/'note.bin'
        self.target=t.ARCHIVE/'note.bin'
        self.data=b'\x00\r\n\x1a'+bytes(range(256))
        self.source.write_bytes(self.data)

    def test_only_completed_files_and_one_row_per_name(self):
        t=self.t
        self.target.write_bytes(b'old')
        for name in ('.upload-x','.archive-y','.transfer-z','.assemble-w'):
            (t.FILES/name).touch()
        (t.ARCHIVE/'folder').mkdir()
        (t.ARCHIVE/'done.bin').touch()
        report=t.list_files()
        self.assertEqual((report['active_count'],report['archived_count']),(1,1))
        self.assertEqual(report['files'],[dict(name='done.bin',bytes=0,archived=True),
                                          dict(name='note.bin',bytes=len(self.data),archived=False)])

    def test_queue_pressure_matches_physical_slots_and_preserves_catalogue(self):
        t=self.t
        self.target.write_bytes(b'old')
        (t.FILES/'.upload-part').write_bytes(b'draft')
        (t.ARCHIVE/'folder').mkdir()
        report=t.list_files()
        q=report['queue']
        self.assertEqual((q['active_slots'],q['free_slots']),(2,t.MAX_FILES-2))
        self.assertEqual((q['active_bytes'],q['archive_bytes']),(len(self.data),3))
        self.assertEqual((report['active_count'],report['archived_count']),(1,0))
        self.assertEqual(self.target.read_bytes(),b'old')

    def test_archive_thresholds_are_opt_in_and_never_delete(self):
        t=self.t
        for n,flags in ((383,[]),(384,['rotation_due']),(511,['rotation_due']),(512,['active_full'])):
            q=t.archive_health(n,[4,100],0,86400,{})
            self.assertEqual(q['warnings'],flags)
            self.assertEqual((q['rotate_at'],q['rotate_to']),(384,256))
        conf={'TID_ARCHIVE_WARN_BYTES':'100','TID_ARCHIVE_WARN_DAYS':'1'}
        self.assertEqual(t.archive_health(0,[0,100],0,86400,conf)['warnings'],['archive_bytes','archive_age'])
        self.assertEqual(t.archive_health(0,[0,99],0,86399,conf)['warnings'],[])
        self.assertEqual(t.archive_health(0,[0,0],5,1,conf)['oldest_archive_age_seconds'],0)
        self.assertIsNone(t.archive_health(0,[0,0],None,0,conf)['oldest_archive_age_seconds'])
        for value in ['-1','abc','0','9'*100]:
            q=t.archive_health(0,[0,100],0,86400,{'TID_ARCHIVE_WARN_DAYS':value})
            self.assertEqual(q['warnings'],['invalid_tid_archive_warn_days'])
        self.assertEqual(self.source.read_bytes(),self.data)

    def test_conflict_retry_and_restore_limit(self):
        t=self.t
        self.target.write_bytes(b'!'*len(self.data))
        with self.assertRaises(ValueError):t.archive_action('file_archive',self.name)
        self.assertEqual(self.source.read_bytes(),self.data)
        self.assertEqual(self.target.read_bytes(),b'!'*len(self.data))
        self.target.write_bytes(self.data)
        self.assertTrue(t.archive_action('file_archive',self.name)['changed'])
        self.assertFalse(t.archive_action('file_archive',self.name)['changed'])
        t.MAX_FILES=1
        busy=t.FILES/'occupied'
        busy.touch()
        with self.assertRaises(ValueError):t.archive_action('file_restore',self.name)
        self.assertTrue(self.target.exists())
        busy.unlink()
        self.assertTrue(t.archive_action('file_restore',self.name)['changed'])
        self.assertFalse(t.archive_action('file_restore',self.name)['changed'])
        self.assertEqual(self.source.read_bytes(),self.data)

    def test_copy_failure_then_cross_volume_retry(self):
        t=self.t
        link=os.link
        def volumes(src,dst,**kw):
            if src==self.source:raise OSError(errno.EXDEV,'different volumes')
            return link(src,dst,**kw)
        with patch.object(t.os,'link',side_effect=volumes):
            with patch.object(t.shutil,'copyfileobj',side_effect=OSError('full')):
                with self.assertRaises(OSError):t.archive_action('file_archive',self.name)
            self.assertEqual(list(t.ARCHIVE.iterdir()),[])
            self.assertEqual(self.source.read_bytes(),self.data)
            self.assertTrue(t.archive_action('file_archive',self.name)['changed'])
            self.assertEqual(self.target.read_bytes(),self.data)
            self.assertFalse(self.source.exists())

    def test_retry_after_interruption_before_source_removal(self):
        t=self.t
        t.sync_directory.side_effect=OSError('interrupted')
        with self.assertRaises(OSError):t.archive_action('file_archive',self.name)
        self.assertEqual(self.source.read_bytes(),self.target.read_bytes())
        t.sync_directory.side_effect=None
        self.assertTrue(t.archive_action('file_archive',self.name)['changed'])
        self.assertEqual(self.target.read_bytes(),self.data)
