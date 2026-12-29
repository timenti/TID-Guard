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
    def test_short_probe_loss_and_replacement(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'storage'))
        import exchange_sd_broker as sd
        from exchange_core import ExchangeError
        from exchange_volumes import DirectoryLease
        from unittest.mock import patch
        with contextlib.ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            fd = os.open(root,os.O_DIRECTORY | os.O_RDONLY)
            stack.callback(os.close,fd)
            info = os.fstat(fd)
            mid = sd.mount_id(fd)
            dev = info.st_dev
            card = dict(dev=dev,base_dev=dev,instance=('A',1))
            meta = dict(filesystem='ext4',media_id='a'*64)
            mount = dict(id=mid,dev=f"{os.major(dev)}:{os.minor(dev)}",path=str(root),
                         root='/',fs='ext4',options=set(sd.MOUNT_FLAGS),super=set())
            broker = sd.Broker(info.st_uid,info.st_gid)
            broker.mount_witness = (card['instance'],mid)
            stack.enter_context(patch.multiple(sd,TARGET=root,mounts=lambda:[mount],
                                lifecycle=lambda **kw:contextlib.nullcontext()))
            stack.enter_context(patch.object(sd,'execute',side_effect=AssertionError('no mounts')))
            stack.enter_context(patch.object(broker,'usb_busy',return_value=False))
            discover = stack.enter_context(patch.object(broker,'discover',return_value=card))
            probe = stack.enter_context(patch.object(broker,'probe',return_value=meta))
            now = stack.enter_context(patch.object(sd.time,'monotonic',return_value=100.))
            def read():
                value, opened = broker.status()
                if value['available']:
                    self.assertIsNotNone(opened)
                    os.close(opened)
                else:
                    self.assertIsNone(opened)
                    self.assertNotIn('generation',value)
                return value
            original = read()
            self.assertTrue(original['writable'])
            lease = DirectoryLease(types.SimpleNamespace(status=read),original,fd)
            discover.side_effect = OSError('poll')
            with self.assertRaises(ExchangeError) as err:
                lease.check(write=True)
            self.assertEqual(err.exception.code,'volume_unavailable')
            discover.side_effect = None
            now.return_value = 101.
            self.assertEqual(read()['generation'],original['generation'])
            lease.check(write=True)
            # Continued failure must not extend the grace period.
            discover.side_effect = OSError('poll')
            self.assertFalse(read()['available'])
            now.return_value = 103.
            self.assertFalse(read()['available'])
            discover.side_effect = None
            now.return_value = 104.1
            second = read()
            self.assertNotEqual(second['generation'],original['generation'])
            with self.assertRaises(ExchangeError) as err:
                lease.check(write=True)
            self.assertEqual(err.exception.code,'volume_changed')
            probe.side_effect = sd.ProbeFailure('error','filesystem_probe_failed','fixture')
            self.assertFalse(read()['available'])
            probe.side_effect = None
            self.assertEqual(read()['generation'],second['generation'])
            meta['media_id'] = 'b'*64
            third = read()
            self.assertNotEqual(third['generation'],second['generation'])
            # Same device number with a new card instance must wait for re-verification.
            card['instance'] = ('B',2)
            self.assertEqual(read()['reason_code'],'mount_verifying')
            broker.mount_witness = (card['instance'],mid)
            fourth = read()
            self.assertNotEqual(fourth['generation'],third['generation'])
            discover.return_value = None
            self.assertFalse(read()['available'])
            discover.return_value = card
            self.assertNotEqual(read()['generation'],fourth['generation'])

    def test_existing_destination_preserves_both_files(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'storage'))
        from exchange_core import ExchangeError
        from exchange_sd import rename_noreplace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'source').write_bytes(b'new')
            (root/'target').write_bytes(b'original')
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(ExchangeError) as err:
                    rename_noreplace(fd,'source',fd,'target')
                self.assertEqual(err.exception.code,'name_exists')
                self.assertEqual((root/'source').read_bytes(),b'new')
                self.assertEqual((root/'target').read_bytes(),b'original')
            finally:
                os.close(fd)

    def test_no_unsafe_rename_fallback(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'storage'))
        from unittest.mock import Mock, patch
        from exchange_core import ExchangeError
        import exchange_sd as sd
        library = types.SimpleNamespace(syscall=Mock())
        with patch.object(sd, 'sys', types.SimpleNamespace(platform='linux',implementation=object())):
            with self.assertRaises(ExchangeError) as err:
                sd._rename_call(library)
            self.assertEqual(err.exception.code,'volume_unsupported')
            library.syscall.assert_not_called()
        import errno
        def unsupported(*args):
            sd.ctypes.set_errno(errno.ENOSYS)
            return -1
        library.renameat2 = Mock(side_effect=unsupported)
        with patch.object(sd.ctypes,'CDLL',return_value=library):
            with self.assertRaises(ExchangeError) as err:
                sd.rename_noreplace(7,'a',8,'b')
            self.assertEqual(err.exception.code,'volume_unsupported')
        library.renameat2.assert_called_once_with(7,b'a',8,b'b',1)
        library.syscall.assert_not_called()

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

    @contextlib.contextmanager
    def _version_fixture(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'storage'))
        from exchange_sd import SDStore
        from exchange_volumes import fd_mount_id
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'card'
            meta = Path(tmp)/'journal'
            root.mkdir(mode=0o700)
            meta.mkdir(mode=0o700)
            fd = os.open(root,os.O_DIRECTORY|os.O_RDONLY)
            try:
                desc = dict(protocol=1,volume_id='sd',available=True,writable=True,state='ready',
                            filesystem='vfat',generation='b'*32,media_id='c'*64,mount_id=fd_mount_id(fd),
                            dev_major=os.major(os.fstat(fd).st_dev),dev_minor=os.minor(os.fstat(fd).st_dev))
                lease = types.SimpleNamespace(fd=fd,check=lambda **kw:None)
                broker = types.SimpleNamespace(status=lambda:desc,open=lambda *a,**kw:contextlib.nullcontext(lease))
                stub = types.SimpleNamespace(meta=meta,storage_guard=contextlib.nullcontext,download_guard=contextlib.nullcontext)
                card = SDStore(stub,broker,desc,reserve_bytes=0)
                target = root/'данные.bin'
                target.write_bytes(b'old')
                initial = card.list_files()[0]['id']
                uid = card.begin_path('web','v1',target.name,6,hashlib.sha256(b'new123').hexdigest(),replace_id=initial)['id']
                card.append('web',uid,0,io.BytesIO(b'new123'),6)
                yield card,target,initial,uid
            finally:
                os.close(fd)

    def test_version_s3_overwrite_and_replay(self):
        with self._version_fixture() as (card,target,initial,uid):
            from exchange_sd_multipart import SDMultipartStore
            card.abort('web',uid)
            card.builtin_store.staging = card.builtin_store.meta
            backend = SDMultipartStore(card)
            src = card.builtin_store.staging/'part'
            for idx, payload in enumerate((b'expanded', b'new_data', b'x')):
                part = backend.create(target.name,'tid','application/octet-stream',{})
                src.write_bytes(payload)
                src.chmod(0o600)
                md = hashlib.md5(payload, usedforsecurity=False).hexdigest()
                backend.save_part(part,target.name,'tid',1,src,len(payload),md,hashlib.sha256(payload).hexdigest())
                for replay in range(2):
                    backend.complete(part,target.name,'tid',[(1,md)],replace=True)
                    self.assertEqual(target.read_bytes(),payload)
                self.assertEqual(card.list_files()[0]['id'],part)
            card.manage('restore',initial,request_id='restore-test',new_name='recovered.bin')
            self.assertEqual((target.parent/'recovered.bin').read_bytes(),b'old')

    def test_version_no_gap_and_trash(self):
        from unittest.mock import patch
        with self._version_fixture() as (card,target,initial,uid):
            real = os.replace
            def swap(*a,**kw):
                self.assertEqual(target.read_bytes(),b'old')
                self.assertTrue(any(f.read_bytes()==b'old' for f in target.parent.rglob(initial)))
                real(*a,**kw)
                self.assertEqual(target.read_bytes(),b'new123')
            with patch('exchange_sd.os.replace',side_effect=swap) as move:
                card.commit('web',uid)
                self.assertEqual(move.call_count,1)
            self.assertEqual(card.list_files()[0]['id'],uid)
            card.manage('restore',initial,request_id='restore-test',new_name='recovered.bin')
            self.assertEqual((target.parent/'recovered.bin').read_bytes(),b'old')
            self.assertEqual(target.read_bytes(),b'new123')

    def test_version_interrupted_publication(self):
        from unittest.mock import patch
        real = os.replace
        for after in (False,True):
            with self._version_fixture() as (card,target,initial,uid):
                def interrupt(*a,**kw):
                    if after: real(*a,**kw)
                    raise OSError('simulated stop')
                with patch('exchange_sd.os.replace',side_effect=interrupt), self.assertRaises(OSError):
                    card.commit('web',uid)
                self.assertEqual(target.read_bytes(),b'new123' if after else b'old')
                self.assertEqual(card.recover()['completed'],1)
                card.commit('web',uid)
                self.assertEqual(target.read_bytes(),b'new123')
                self.assertEqual(card.list_files(deleted=True)[0]['id'],initial)

    def test_version_refuse_foreign_and_low_space(self):
        from unittest.mock import patch
        with self._version_fixture() as (card,target,initial,uid):
            from exchange_core import ExchangeError
            with patch.object(card,'_capacity',return_value={'available_for_new_upload_bytes':2}), self.assertRaises(ExchangeError):
                card.commit('web',uid)
            self.assertEqual(target.read_bytes(),b'old')
            with patch('exchange_sd.rename_noreplace',side_effect=OSError('stop before backup rename')), self.assertRaises(OSError):
                card.commit('web',uid)
            self.assertEqual(target.read_bytes(),b'old')
            target.write_bytes(b'foreign')
            self.assertEqual(card.recover()['blocked'],1)
            self.assertEqual(target.read_bytes(),b'foreign')
            self.assertEqual(list(target.parent.rglob(initial))[0].read_bytes(),b'old')
            with self.assertRaises(ExchangeError):card.commit('web',uid)
