"""Real temporary SQLite and files. Simulated flock failures, no storage services."""
from contextlib import nullcontext
import importlib.util
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

def module():
    path=Path(__file__).resolve().parents[1]/'storage'/'exchange_core.py'
    spec=importlib.util.spec_from_file_location('fixture_exchange_core',path)
    core=importlib.util.module_from_spec(spec)
    fake=SimpleNamespace(LOCK_EX=2,LOCK_NB=4,LOCK_UN=8,flock=Mock())
    with patch.dict(sys.modules,fcntl=fake):
        spec.loader.exec_module(core)
    if os.name=='nt':
        api=SimpleNamespace(**vars(os))
        api.O_CLOEXEC=api.O_NOFOLLOW=api.O_NONBLOCK=0
        api.open=lambda p,f:os.open(p,f|os.O_BINARY)
        core.os=api
    return core


class LocalFiles(unittest.TestCase):
    def setUp(self):
        self.core=c=module()
        self.store=s=c.Exchange.__new__(c.Exchange)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s.ready=s.locks=s.staging=Path(tmp.name)
        s.lock_path=s.locks/'metadata'
        s.lock_path.touch()
        s.mutex=threading.Lock()
        s.db_path=s.ready/'db'
        s.storage_guard=nullcontext
        s._capacity=lambda db:dict(free_bytes=100,pending_bytes=5)
        s.reserve=0
        self.key='b'*32
        self.file=s.staging/self.key
        self.file.write_bytes(b'ab_tail')
        with s._locked() as db:
            db.executescript("""
              CREATE TABLE uploads(id,actor,name,name_key,size,sha,offset,state,error_code,error_message);
              CREATE TABLE objects(id,name_key,deleted);
              CREATE TABLE operations(object_id,new_name,state);
            """)
            db.execute("INSERT INTO uploads VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
                       (self.key,'owner','Note','note',5,'0'*64,2,'receiving'))
            db.commit()
        c.fcntl.flock.reset_mock()

    def test_closed_on_lock_and_unlock_failures(self):
        c,s=self.core,self.store
        for scope in (s._locked,lambda:s._upload_lock(self.key)):
            for failures in ([OSError('lock')],[None,OSError('unlock')]):
                c.fcntl.flock.side_effect=failures
                with self.assertRaises(OSError):
                    with scope():pass
                with self.assertRaises(OSError):os.fstat(c.fcntl.flock.call_args.args[0])

    def test_contention_and_io_failure_differ(self):
        c,s=self.core,self.store
        c.fcntl.flock.side_effect=BlockingIOError()
        with self.assertRaises(c.ExchangeError) as err:
            with s._upload_lock(self.key):pass
        self.assertEqual(err.exception.code,'upload_busy')
        c.fcntl.flock.side_effect=None
        with self.assertRaises(BlockingIOError):
            with s._upload_lock(self.key):raise BlockingIOError()

    def test_interruption_then_resume(self):
        s=self.store
        with self.assertRaises(self.core.ExchangeError) as err:
            s.append('owner',self.key,2,io.BytesIO(b'x'),3)
        self.assertEqual(err.exception.code,'incomplete_chunk')
        self.assertEqual(self.file.read_bytes(),b'ab')
        self.assertEqual(s.status('owner',self.key)['offset'],2)
        self.assertEqual(s.append('owner',self.key,2,io.BytesIO(b'cde'),3)['offset'],5)
        self.assertEqual(self.file.read_bytes(),b'abcde')
        with self.assertRaises(self.core.ExchangeError):
            s.append('owner',self.key,2,io.BytesIO(b'xxx'),3)
        self.assertEqual(self.file.read_bytes(),b'abcde')

    def test_download_releases_file_on_metadata_error(self):
        c,s=self.core,self.store
        s.objects=s.ready
        s.download_guard=nullcontext
        info=c.identity(self.file.stat())
        s._object=Mock(return_value=dict(zip(('dev','ino','size','mtime'),info),id=self.key))
        self.assertEqual(list(s.iter_download(object_id=self.key,head=True)),[])
        self.assertEqual(b''.join(s.iter_download(object_id=self.key,start=1,end=4)),b'b_t')
        for fault in ('fstat','unlock','cancel'):
            with self.subTest(fault=fault):
                fd=c.open_regular(self.file)
                c.fcntl.flock.side_effect=[None,OSError('unlock')] if fault=='unlock' else None
                try:
                    with patch.object(c,'open_regular',side_effect=lambda p,*_,fd=fd:fd if p==self.file else os.open(p,os.O_RDWR)), \
                         patch.object(c.os,'fstat',side_effect=OSError('stat') if fault=='fstat' else os.fstat):
                        stream=s.iter_download(object_id=self.key)
                        if fault=='cancel':
                            with patch.object(c,'BLOCK',2):
                                self.assertEqual(next(stream),b'ab')
                                stream.close()
                        else:
                            with self.assertRaises(OSError): next(stream)
                    with self.assertRaises(OSError): os.fstat(fd)
                finally:
                    c.fcntl.flock.side_effect=None
                    try:os.close(fd)
                    except OSError:pass

    def test_pending_names(self):
        with self.store._locked() as db:
            db.execute("INSERT INTO operations VALUES('c','Next','pending')")
            for name in ('nOTe','NEXT'):
                with self.assertRaises(self.core.ExchangeError) as err:
                    self.store._name_free(db,name)
                self.assertEqual(err.exception.code,'name_exists')
            self.store._name_free(db,'free')
