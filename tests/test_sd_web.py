# Temporary Linux folder, never a mounted user card.
import contextlib
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux filesystem API')
class SDWeb(unittest.TestCase):
    def test_conditional_replacement(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'storage'))
        from exchange_core import ExchangeError
        from exchange_sd import SDStore
        from exchange_volumes import fd_mount_id
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'card'
            meta=Path(tmp)/'journal'
            root.mkdir(mode=0o700)
            meta.mkdir(mode=0o700)
            fd=os.open(root,os.O_DIRECTORY|os.O_RDONLY)
            self.addCleanup(os.close,fd)
            desc=dict(protocol=1,volume_id='sd',available=True,writable=True,state='ready',
                      filesystem='ext4',generation='b'*32,media_id='c'*64,mount_id=fd_mount_id(fd),
                      dev_major=os.major(os.fstat(fd).st_dev),dev_minor=os.minor(os.fstat(fd).st_dev))
            lease=types.SimpleNamespace(fd=fd,check=lambda **kw:None)
            broker=types.SimpleNamespace(status=lambda:desc,open=lambda *a,**kw:contextlib.nullcontext(lease))
            stub=types.SimpleNamespace(meta=meta,storage_guard=contextlib.nullcontext,download_guard=contextlib.nullcontext)
            card=SDStore(stub,broker,desc,reserve_bytes=0)
            target=root/'отчёт.txt'
            target.write_bytes(b'old')
            initial=card.list_files()[0]['id']
            def begin(rid,oid):
                return card.begin_path('web',rid,target.name,3,hashlib.sha256(b'new').hexdigest(),replace_id=oid)['id']
            with self.assertRaises(ExchangeError):begin('reject',None)
            uid=begin('r1',initial)
            self.assertEqual(begin('r1',initial),uid)
            with self.assertRaises(ExchangeError):begin('r1',None)
            with self.assertRaises(ExchangeError):begin('r2',initial)
            card.append('web',uid,0,io.BytesIO(b'new'),3)
            self.assertEqual(target.read_bytes(),b'old')
            card.commit('web',uid)
            self.assertEqual(target.read_bytes(),b'new')
            self.assertEqual(card.list_files(deleted=True)[0]['id'],initial)
            self.assertTrue(any(f.read_bytes()==b'old' for f in root.rglob(initial) if f.is_file()))
            with self.assertRaises(ExchangeError):begin('stale',initial)
            uid=begin('r3',card.list_files()[0]['id'])
            card.append('web',uid,0,io.BytesIO(b'new'),3)
            target.write_bytes(b'external change')
            with self.assertRaises(ExchangeError):card.commit('web',uid)
            self.assertEqual(target.read_bytes(),b'external change')
            card.abort('web',uid)
