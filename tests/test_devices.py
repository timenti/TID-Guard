"""Disposable client identities and HTTP listeners only. No installed configuration."""
import base64
import contextlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'storage'))
sys.path.insert(0,str(ROOT/'guard'))
from guard_storage import map_request
if os.name=='nt': sys.modules['fcntl']=types.ModuleType('fcntl')
try:
    from guard_devices import Devices,volume_key
    from exchange_core import ExchangeError
    from exchange_host import HostConnections
    from exchange_s3 import S3Server,S3Application
    from exchange_s3_namespace import KVMNamespace
finally:
    if os.name=='nt': del sys.modules['fcntl']

class DiscoveryTest(unittest.TestCase):
    def test_slow_offline_host_and_recovery(self):
        clock=[0]
        calls=[]
        class Client:
            def volumes(self):
                calls.append(clock[0])
                clock[0]+=3
                if len(calls)==1:raise OSError()
                return []
        hosts=HostConnections(None,path='unused',client_factory=lambda cfg:Client())
        cfg=dict(host_id='test',tls_certificate_sha256='test',last_volumes=[dict(id='c')])
        with patch('exchange_host.time.monotonic',side_effect=lambda:clock[0]):
            self.assertFalse(hosts._current(cfg)[0]['available'])
            self.assertFalse(hosts._current(cfg)[0]['writable'])
            self.assertEqual(len(calls),1)
            clock[0]+=2.1
            self.assertEqual(hosts._current(cfg),[])
            hosts._current(cfg,refresh=True)
            self.assertEqual(len(calls),3)


class DeviceTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.store=types.SimpleNamespace(meta=self.root,file_policy=lambda:{'mode':'full'})
        self.db=Devices(self.store)
        self.dirs={'builtin':'Internal','sd':'Card'}
    def create(self,kind='phone',mode='auto'):
        return self.db.owner(dict(action='create',name='Test',kind=kind,mode=mode,rights=['download'],volumes=['builtin']),self.dirs)
    def decide(self,action='approve'):
        row=self.db.panel(dict(action='show'))['device']
        self.db.panel(dict(action=action,id=row['id'],version=row['version']))
    def phone(self):
        ticket=self.create()
        claim=dict(action='claim',**ticket)
        with self.assertRaises(ExchangeError): self.db.owner(claim,{})
        self.decide()
        result=self.db.owner(claim,{})
        with self.assertRaises(ExchangeError): self.db.owner(claim,{})
        return result

    def test_host_only_approval_and_revocation(self):
        usb=lambda data:self.db.usb_pair(data,'192.168.9.2')
        ask=usb(dict(action='host_begin',name='Windows-PC'))
        claim=dict(action='host_claim',**ask)
        self.assertTrue(self.db.panel(dict(action='show'))['device']['usb_host'])
        self.assertTrue(usb(claim)['wait'])
        self.decide()
        with self.assertRaises(ExchangeError):usb(dict(claim,action='usb_claim'))
        with self.assertRaises(ExchangeError):usb(dict(claim,ticket='wrong'))
        fake=types.SimpleNamespace(usb_host_ipv4='192.168.9.2',usb_kvm_ipv4='192.168.9.1',
            _certificate=lambda did:dict(tls_pfx_base64='fixture',tls_certificate_sha256='0'*64))
        module=types.SimpleNamespace(WindowsSetup=lambda *args:fake)
        with patch.dict(sys.modules,exchange_windows=module):
            result=usb(claim)
        self.assertNotIn('access',result)
        self.assertEqual(result['host']['host_id'],ask['id'])
        self.assertEqual(len(result['monitor']),64)
        with self.assertRaises(ExchangeError):usb(claim)
        connections=HostConnections(self.store)
        if os.name=='nt':
            legacy=patch('exchange_host.load_hosts',side_effect=lambda path:[])
            legacy.start()
            self.addCleanup(legacy.stop)
        self.assertEqual(len(connections._rows()),1)
        self.assertNotIn('tls_pfx_base64',connections._rows()[0])
        self.decide('block')
        self.assertEqual(connections._rows(),[])
        self.decide('revoke')
        with self.db.db(False) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM usb_hosts').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM usb_credentials').fetchone()[0],0)

    def test_usb_pair_approval_scope_and_revocation(self):
        begin=dict(action='usb_begin',name='Test-PC')
        usb=lambda data:self.db.usb_pair(data,'192.168.9.2')
        ask=usb(begin)
        claim=dict(action='usb_claim',**ask)
        self.assertTrue(usb(claim)['wait'])
        self.assertEqual(self.db.panel(dict(action='show'))['code'],ask['code'])
        with self.assertRaises(ExchangeError):usb(begin)
        self.decide()
        with self.assertRaises(ExchangeError):self.db.owner(dict(action='claim',**ask),{})
        with self.assertRaises(ExchangeError):usb(dict(claim,ticket='wrong'))
        credentials=usb(claim)
        with self.assertRaises(ExchangeError):usb(claim)
        access=credentials['access']
        with self.assertRaises(ExchangeError):self.db.lookup(access)
        with self.assertRaises(ExchangeError):self.db.lookup(access,legacy=True,usb=True)
        device=self.db.lookup(access,usb=True)
        self.assertEqual(device['volumes'],['builtin','sd'])
        self.assertEqual(device['kind'],'usb')
        self.assertTrue(self.db.continuing(device))
        self.decide('block')
        self.assertFalse(self.db.continuing(device))
        with self.assertRaises(ExchangeError):self.db.lookup(access,usb=True)
        self.decide('approve')
        self.db.lookup(access,usb=True)
        self.decide('revoke')
        with self.assertRaises(ExchangeError):self.db.lookup(access,usb=True)
        with self.assertRaises(ExchangeError):self.db.lookup(self.phone()['access'],usb=True)

    def test_usb_pair_timeout(self):
        ip='192.168.9.2'
        ask=self.db.usb_pair(dict(action='usb_begin',name='Host'),ip)
        with patch('guard_devices.time.time',return_value=time.time()+61):
            with self.assertRaises(ExchangeError):self.db.usb_pair(dict(action='usb_claim',**ask),ip)
            self.assertFalse(self.db.panel(dict(action='overview'))['request'])

    def test_independent_volume_rights(self):
        from exchange_s3 import S3Error
        ticket=self.db.owner(dict(action='create',name='Test',kind='phone',mode='auto',rights=['download'],volumes=['builtin','sd']),self.dirs)
        self.decide()
        self.db.owner(dict(action='claim',**ticket),{})
        r=self.db.panel({'action':'show'})['device']
        req=dict(action='volume_rights',id=r['id'],version=r['version'],volume='sd',rights=['upload'])
        with self.assertRaises(ExchangeError):self.db.panel(dict(req,volume='other'))
        with self.assertRaises(ExchangeError):self.db.panel(dict(req,rights=['upload','overwrite']))
        self.db.panel(req)
        with self.assertRaises(ExchangeError):self.db.panel(req)
        policy=self.db.panel({'action':'show'})['device']
        self.assertEqual(policy['volume_rights'],{'builtin':['download'],'sd':['upload']})
        ns=object.__new__(KVMNamespace)
        ns.device=policy
        drive=lambda k:types.SimpleNamespace(volume_id=k,generation=None)
        ns.need('download',drive('builtin'))
        ns.need('upload',drive('sd'))
        for operation,volume in [('download','sd'),('upload','builtin'),('delete','sd'),('overwrite','sd')]:
            with self.assertRaises(S3Error):ns.need(operation,drive(volume))

    def test_display_activity(self):
        import io,time
        activity=self.db.activity
        server=types.SimpleNamespace(wfile=io.BytesIO())
        activity.pump(server,b"abc",[b"",b"def"],"KVM/file",6,"test")
        self.assertEqual(server.wfile.getvalue(),b"abcdef")
        item,=activity.snapshot()
        self.assertEqual((item['done'],item['total'],item['finished']),(6,6,True))
        self.assertFalse((self.root/'.lcd-web').exists())
        other=Devices(self.store).activity
        other.source='s3'
        other.update('test','Laptop','KVM/file',True,3,7,'device')
        worker=other.worker
        try:
            for _ in range(50):
                if any(r['device']=='device' for r in activity.snapshot()):break
                time.sleep(.02)
            self.assertTrue(any(r['device']=='device' and r['done']==3 for r in activity.snapshot()))
        finally:
            with other.lock:other.current.clear()
            worker.join(2)
        self.assertFalse((self.root/'.lcd-s3').exists())

    def test_guest_binding(self):
        scope='a'*40
        options=dict(guest=scope,ceiling=['download'],valid=int(time.time())+30)
        create=dict(action='create',name='Test',kind='phone',mode='auto',rights=['download'],volumes=['builtin'])
        with self.assertRaises(ExchangeError):
            self.db.owner(dict(create,rights=['upload']),self.dirs,**options)
        item=self.db.owner(create,self.dirs,**options)
        other=dict(options,guest='b'*40)
        self.assertEqual(self.db.owner(dict(action='list'),self.dirs,**other)['devices'],[])
        self.decide()
        with self.assertRaises(ExchangeError):
            self.db.owner(dict(item,action='claim'),{},**other)
        phone=self.db.owner(dict(item,action='claim'),{},**options)
        device=self.db.lookup(phone['access'])
        self.assertTrue(self.db.continuing(device))
        with self.assertRaises(ExchangeError):
            self.db.panel(dict(action='volume_rights',id=item['id'],version=device['version'],volume='builtin',rights=['upload']))
        with patch('guard_devices.time.time',return_value=time.time()+40):
            self.assertFalse(self.db.continuing(device))
        self.assertTrue(self.db.sync_guests({scope:int(time.time())+30})['active'])
        self.db.sync_guests({})
        self.assertFalse(self.db.continuing(device))
        with self.assertRaises(ExchangeError):self.db.lookup(phone['access'])

    @unittest.skipIf(os.name=='nt','POSIX file store')
    def test_single_download(self):
        import hashlib,io
        from exchange_core import Exchange
        store=Exchange(self.root/'links',reserve_bytes=0)
        for payload in (b'',b'abc'):
            name=str(len(payload))
            upload=store.begin('local',name,name,len(payload),hashlib.sha256(payload).hexdigest())
            if payload:store.append('local',upload['id'],0,io.BytesIO(payload),len(payload))
            store.commit('local',upload['id'])
            oid=next(r['id'] for r in store.list_files() if r['name']==name)
            args=dict(request_id='g.test.'+name,expires_at=int(time.time())+1000,once=True)
            token=store.create_grant(oid,**args)['token']
            self.assertEqual(b''.join(store.iter_download(token,head=True,end=0)),b'')
            self.assertEqual(b''.join(store.iter_download(token)),payload)
            self.assertTrue(store.create_grant(oid,**args)['used'])
            with self.assertRaises(ExchangeError):list(store.iter_download(token))
        self.assertEqual(len(store.grants('g.test.')),2)
        self.assertEqual(store.grants('g.other.'),[])

    def test_owner(self):
        url='/exchange/api/devices'
        self.assertEqual(map_request('POST',url,'owner'),'/api/devices')
        self.assertIsNone(map_request('POST',url,'guest',guest_files=True))
        self.assertIsNone(map_request('POST','/exchange/api/guard/devices','owner'))
        key=self.phone()
        summary=self.db.owner({'action':'list'},self.dirs)
        self.assertNotIn(key['secret'],json.dumps(summary))
        self.assertNotIn(key['access'],json.dumps(summary))
        self.decide('block')
        with self.assertRaises(ExchangeError): self.db.lookup(key['access'])
        self.decide()
        old=self.db.lookup(key['access'])
        self.db.owner(dict(action='edit',id=old['id'],version=old['version'],mode='auto',rights=['upload'],volumes=['sd']),self.dirs)
        with self.assertRaises(ExchangeError): self.db.lookup(key['access'])
        with self.assertRaises(ExchangeError): self.db.panel(dict(action='approve',id=old['id'],version=old['version']))
        self.decide()
        self.assertEqual(self.db.lookup(key['access'])['volumes'],['sd'])
        self.decide('revoke')
        with self.assertRaises(ExchangeError): self.db.lookup(key['access'])
        self.assertIsNone(self.db.lookup('legacy',True))

    def test_web_edit_requires_physical_decision(self):
        key=self.phone()
        original=self.db.lookup(key['access'])
        for action in ('reject','expire'):
            current=self.db.panel(dict(action='show'))['device']
            req=self.db.owner(dict(action='edit',id=original['id'],version=current['version'],mode='auto',
                                   rights=['delete'],volumes=['sd']),self.dirs)
            self.assertTrue(self.db.panel(dict(action='show'))['editing'])
            if action=='expire':
                with patch('guard_devices.time.time',return_value=req['until']):
                    self.db.panel(dict(action='show'))
            else:self.decide('reject')
            saved=self.db.panel(dict(action='show'))['device']
            self.assertEqual(saved['state'],'blocked')
            self.assertEqual(saved['rights'],original['rights'])
            self.assertEqual(saved['volumes'],original['volumes'])

    def test_volume_binding(self):
        vid='host_'+'a'*32+'_c'
        a=dict(id=vid,generation='b'*32,available=True,computer='OFFICE',disk_label='C:',namespace_path='Portable KVM/OFFICE/C')
        b=dict(a,generation='d'*32)
        ns=object.__new__(KVMNamespace)
        ns.device={'volumes':[volume_key(a)]}
        ns.registry=types.SimpleNamespace(describe=lambda:dict(volumes=[b]))
        self.assertFalse(ns.descriptors())
        b.update(a)
        self.assertEqual(ns.descriptors()[0]['id'],vid)
        self.assertEqual(ns.descriptors()[0]['prefix'],'Portable KVM/OFFICE/C')
        a.update(id=vid[:-1]+'v2'+'c'*24)
        self.assertEqual(volume_key(a),volume_key(dict(a,generation='e'*32)))

    def test_restart_preserves_only_approved_pc_volumes(self):
        from exchange_s3 import S3Error
        ns=object.__new__(KVMNamespace)
        host='host_'+'a'*32+'_'
        def disk(letter,number,boot):
            return dict(id=host+'v2'+number*24,generation=boot*32,available=True,
                        computer='HOME',disk_label=letter+':')
        before=[disk('C','1','b'),disk('D','2','c')]
        after=[disk('C','1','d'),disk('D','2','e')]
        keys=[volume_key(d) for d in before]
        ns.registry=types.SimpleNamespace(describe=lambda:dict(volumes=after))
        ns.device=dict(volumes=[host+'c@'+'b'*32,host+'d@'+'c'*32],rights=['download'])
        self.assertEqual(ns.descriptors(),[])
        ns.device=dict(volumes=keys,rights=['download'],volume_rights={keys[1]:[]})
        self.assertEqual([x['prefix'] for x in ns.descriptors()],['Portable KVM/HOME/C','Portable KVM/HOME/D'])
        def select(d):return types.SimpleNamespace(volume_id=d['id'],generation=d['generation'])
        ns.need('download',select(after[0]))
        with self.assertRaises(S3Error):ns.need('download',select(after[1]))
        after[0]=disk('C','3','d')
        self.assertEqual([x['disk_label'] for x in ns.descriptors()],['D:'])
        with self.assertRaises(S3Error):ns.need('download',select(after[0]))

    def test_approval_duration(self):
        ticket=self.create()
        self.assertEqual(ticket['until']-ticket['server_time'],60)
        row=self.db.panel({'action':'show'})['device']
        self.assertEqual(row['approval_until'],ticket['until'])
        with patch('guard_devices.time.time',return_value=ticket['until']):
            with self.assertRaises(ExchangeError):
                self.db.panel(dict(action='approve',id=row['id'],version=row['version']))
            self.assertEqual(self.db.panel({'action':'show'})['count'],0)
        laptop=self.create('windows','confirm')
        self.assertEqual(laptop['until']-laptop['server_time'],120)

    def test_windows_only_confirm_and_existing_phone(self):
        for mode in ('auto','hello'):
            with self.assertRaises(ExchangeError):self.create('windows',mode)
        phone=self.phone()
        ticket=self.create('windows','confirm')
        with self.db.db() as db:
            db.execute("UPDATE devices SET mode='auto',state='active',mount='old' WHERE id=?",(ticket['id'],))
        migrated=type(self.db)(self.store)
        with migrated.db() as db:
            row=db.execute("SELECT mode,mount FROM devices WHERE id=?",(ticket['id'],)).fetchone()
            self.assertEqual(tuple(row),('confirm',None))
        self.assertTrue(migrated.lookup(phone['access']))
        with self.assertRaises(ExchangeError):
            migrated.policy(dict(rights=['upload','overwrite'],volumes=['builtin']),['builtin'])

    def test_local_host_labels(self):
        host='a'*32
        sources={host:dict(name='PC',disks=['C'])}
        self.assertNotIn('accounts',self.db.hosts(sources)['hosts'][0])
        edit=dict(host=host,revision=0,alias='Студия')
        self.assertEqual(self.db.hosts(sources,edit)['hosts'][0]['alias'],edit['alias'])
        self.assertFalse(self.db.panel(dict(action='directory'))['clients'])
        with self.assertRaises(ExchangeError):self.db.hosts(sources,edit)
        with self.assertRaises(ExchangeError):self.db.hosts({},dict(edit,revision=1))
        with self.assertRaises(ExchangeError):self.db.hosts(sources,dict(edit,revision=1,accounts=['A','a']))

    def test_expiry(self):
        row=self.create()
        with patch('guard_devices.time.time',return_value=row['until']+1):
            self.assertEqual(self.db.panel({'action':'show'})['count'],0)
        with self.assertRaises(ExchangeError): self.db.owner({'action':'disable_legacy'},{})

    @unittest.skipUnless(__import__('importlib.util').util.find_spec('cryptography'),'install cryptography to run RSA tests')
    def test_pinned_tpm(self):
        import guard_tpm as t
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding,rsa
        def generate():
            return rsa.generate_private_key(public_exponent=65537,key_size=2048)
        def modulus(key):
            return key.public_key().public_numbers().n.to_bytes(256,'big')
        def area(key,ak=False):
            header='0001000b00050472000000100014000b' if ak else '0001000b00040472000000100010'
            return bytes.fromhex(header+'0800000000000100')+modulus(key)
        def sign(key,data):
            return key.sign(data,padding.PKCS1v15(),hashes.SHA256())
        key,ak=generate(),generate()
        ticket=self.create('windows','confirm')
        did=ticket['id']
        mount=secrets.token_hex(16)
        def send(action,**extra):
            nonce,stamp=secrets.token_hex(16),int(time.time())
            msg=f'TID1|{action}|{did}|{mount}|{nonce}|{stamp}|confirm'.encode()
            if action.startswith('ek_'):
                fields=([extra['ak']]+extra['certs'] if action=='ek_begin' else
                        [extra[k] for k in ('ak','subject','signed','signature')])
                msg+=b'|'+t.sha('|'.join(fields).encode()).hex().encode()
            return self.db.windows(dict(action=action,id=did,mode='confirm',mount=mount,nonce=nonce,
                stamp=stamp,proof=t.encode(sign(key,msg)),**extra),'127.0.0.1')
        def evidence(nonce,authority=ak,subject=None):
            subject=subject or area(key)
            name=t.tpm2b(t.name(subject))
            signed=bytes.fromhex('ff5443478017')+t.tpm2b(t.name(area(authority,True)))+t.tpm2b(nonce)+bytes(25)+name+name
            return dict(ak=t.encode(area(authority,True)),subject=t.encode(subject),
                        signed=t.encode(signed),signature=t.encode(sign(authority,signed)))
        def challenge():
            return t.decode(send('challenge')['challenge'],32)
        def pin(value):
            with self.db.db() as db:t.enroll(db,value,int(time.time()))
        # A previous installation already granted a mount before the upgrade.
        with self.db.db() as db:
            db.execute("UPDATE devices SET state='active',ticket=NULL,pub=?,mount=?,until=? WHERE id=?",
                       (t.encode(modulus(key)),mount,int(time.time())+300,did))
        with self.assertRaises(ExchangeError):send('lease')
        with self.assertRaises(ExchangeError):send('open')
        fp=t.fingerprint(dict(id=did,pub=t.encode(modulus(key))),area(ak,True))
        self.assertFalse(send('attest',**evidence(challenge()))['tpm_verified'])
        with self.assertRaises(ValueError):pin(fp)  # paired mount still open
        send('close')
        with self.assertRaises(ValueError):pin('0'*64)
        with patch('guard_devices.time.time',return_value=time.time()+601):
            with self.assertRaises(ValueError):pin(fp)
        pin(fp)
        mount=secrets.token_hex(16)
        self.assertTrue(send('status')['tpm_required'])
        # A software EK in a unit test models ActivateCredential only. Supplying
        # a public certificate is never sufficient to promote this device.
        import guard_factory as factory
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
        import hmac
        self.assertEqual(len(factory.anchors()),12)
        attempt=dict(ak=t.encode(area(ak,True)),certs=['AA==']*3)
        with self.assertRaises(ExchangeError):send('ek_begin',**attempt)
        with self.assertRaises(ExchangeError):send('ek_finish',**evidence(bytes(32)))
        ek=generate()
        expiry=int(time.time())+600
        def factory_proof():
            with patch('guard_factory.certificate',return_value=(ek.public_key(),False,expiry)):
                reply=send('ek_begin',**attempt)
                self.assertTrue(reply['ek_chain'])
                blob=t.decode(reply['credential'],328)
            self.assertEqual(len(blob),328)
            seed=ek.decrypt(blob[72:],padding.OAEP(padding.MGF1(hashes.SHA256()),hashes.SHA256(),b'IDENTITY\0'))
            identity=t.name(area(ak,True))
            mac_key=hmac.digest(seed,bytes.fromhex('00000001')+b'INTEGRITY\0'+bytes.fromhex('00000100'),'sha256')
            self.assertEqual(blob[4:36],hmac.digest(mac_key,blob[36:70]+identity,'sha256'))
            aes=hmac.digest(seed,bytes.fromhex('00000001')+b'STORAGE\0'+identity+bytes.fromhex('00000080'),'sha256')[:16]
            decrypt=Cipher(algorithms.AES(aes),factory.CFB(bytes(16))).decryptor()
            secret=decrypt.update(blob[36:70])+decrypt.finalize()
            self.assertEqual(secret[:2],b'\x00\x20')
            return evidence(t.sha(b'TID-EK1|'+secret[2:]+did.encode()+mount.encode()+area(ak,True)))
        stale=factory_proof()
        self.assertFalse(send('status')['ek_verified'])
        with patch('guard_devices.time.time',return_value=time.time()+61):
            with self.assertRaises(ExchangeError):send('ek_finish',**stale)
        valid=factory_proof()
        for bad in (stale,evidence(bytes(32)),dict(valid,signature=t.encode(bytes(256)))):
            with self.assertRaises(ExchangeError):send('ek_finish',**bad)
        self.assertTrue(send('ek_finish',**valid)['ek_verified'])
        with self.assertRaises(ExchangeError):send('ek_finish',**valid)
        self.assertTrue(send('status')['ek_verified'])
        self.assertFalse(send('status')['tpm_verified'])
        # A fresh user process must see the stored result without inheriting
        # a mount or an attestation session from a previous diagnostic.
        mount=secrets.token_hex(16)
        status=send('status')
        self.assertTrue(status['ek_verified'] and status['wait'])
        self.assertFalse(status['tpm_verified'])
        for action in ('open','lease'):
            with self.assertRaises(ExchangeError):send(action)
        # Windows can reject a subsequent activation after ek_begin.
        factory_proof()
        with patch('guard_devices.time.time',return_value=time.time()+61):
            self.assertTrue(send('status')['ek_verified'])
        self.assertTrue(send('attest',**evidence(challenge()))['tpm_verified'])
        self.assertTrue(send('status')['wait'])
        with self.assertRaises(ExchangeError):send('lease')
        mount=secrets.token_hex(16)
        with patch('guard_devices.time.time',return_value=expiry):
            self.assertFalse(send('status')['ek_verified'])
        for action in ('open','lease'):
            with self.assertRaises(ExchangeError):send(action)
        self.assertFalse(self.db.panel(dict(action='show'))['request'])
        nonce=challenge()
        good=evidence(nonce)
        invalid=bytearray(area(key))
        invalid[7]&=0xfd
        for bad in (evidence(bytes(32)),evidence(nonce,generate()),evidence(nonce,subject=area(generate())),
                    evidence(nonce,subject=bytes(invalid)),dict(good,signature=t.encode(bytes(256))),
                    dict(good,ak='AA=='),dict(good,signed='!'),dict(good,subject=None)):
            with self.assertRaises(ExchangeError):send('attest',**bad)
        with patch('guard_devices.time.time',return_value=time.time()+61):
            with self.assertRaises(ExchangeError):send('attest',**good)
        first=mount
        mount=secrets.token_hex(16)
        with self.assertRaises(ExchangeError):send('attest',**good)
        mount=first
        self.assertTrue(send('attest',**good)['tpm_verified'])
        with self.assertRaises(ExchangeError):send('attest',**good)
        with self.assertRaises(ExchangeError):send('open')  # expired EK despite a valid Certify
        self.assertTrue(send('ek_finish',**factory_proof())['ek_verified'])
        self.assertTrue(send('open')['wait'])
        with self.assertRaises(ExchangeError):send('lease')
        self.decide()
        self.assertFalse(send('open')['wait'])
        grant=send('lease')
        mount=secrets.token_hex(16)
        with self.assertRaises(ExchangeError):send('open')
        self.assertTrue(send('attest',**evidence(challenge()))['tpm_verified'])
        with self.assertRaises(ExchangeError):send('lease')
        with patch('guard_devices.time.time',return_value=time.time()+130):
            self.assertFalse(send('status')['tpm_verified'])
            self.assertEqual(self.db.lookup(grant['access'])['id'],did)
        mount=first
        send('close')
        with self.assertRaises(ExchangeError):send('open')
        with self.assertRaises(ExchangeError):self.db.lookup(grant['access'])

    @unittest.skipUnless(__import__('importlib.util').util.find_spec('cryptography'),'install cryptography to run RSA tests')
    def test_laptop(self):
        self.laptop(False)

    def test_remember_owner_laptop(self):
        self.laptop(True)

    def test_guest_laptop_still_requires_approval(self):
        self.laptop(False,guest=True)

    def test_phone_cannot_enable_windows_restore(self):
        self.phone()
        with self.assertRaises(ExchangeError):self.decide('remember')

    def laptop(self,remember,guest=False):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding,rsa
        import guard_tpm as t
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        ak=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        def modulus(key):
            return key.public_key().public_numbers().n.to_bytes(256,'big')
        def area(key,ak=False):
            header='0001000b00050472000000100014000b' if ak else '0001000b00040472000000100010'
            return bytes.fromhex(header+'0800000000000100')+modulus(key)
        def sign(key,data):
            return key.sign(data,padding.PKCS1v15(),hashes.SHA256())
        def evidence(nonce,authority=ak,subject=None):
            subject=subject or area(key)
            name=t.tpm2b(t.name(subject))
            signed=bytes.fromhex('ff5443478017')+t.tpm2b(t.name(area(authority,True)))+t.tpm2b(nonce)+bytes(25)+name+name
            return dict(ak=t.encode(area(authority,True)),subject=t.encode(subject),
                        signed=t.encode(signed),signature=t.encode(sign(authority,signed)))
        if guest:
            ticket=self.db.owner(dict(action='create',name='Guest',kind='windows',mode='confirm',
                                rights=['download'],volumes=['builtin']),self.dirs,
                                guest='b'*40,ceiling=['download'],valid=int(time.time())+30)
        else:
            ticket=self.create('windows','confirm')
        did=ticket['id']
        mount=secrets.token_hex(16)
        def request(action,mode='confirm',**extra):
            nonce,stamp=secrets.token_hex(16),int(time.time())
            msg=f'TID1|{action}|{did}|{mount}|{nonce}|{stamp}|{mode}'
            if action=='settings':msg+='|'+str(extra['revision'])+'|'+','.join(sorted(set(extra['rights'])))
            if action in ('ek_begin','ek_finish'):
                fields=[extra['ak'],*extra['certs']] if action=='ek_begin' else [extra[k] for k in ('ak','subject','signed','signature')]
                msg+='|'+t.sha('|'.join(fields).encode('ascii')).hex()
            msg=msg.encode()
            proof=key.sign(msg,padding.PKCS1v15(),hashes.SHA256())
            return dict(action=action,id=did,mode=mode,mount=mount,nonce=nonce,stamp=stamp,
                        proof=base64.b64encode(proof).decode(),**extra)
        send=lambda req:self.db.windows(req,'127.0.0.1')
        pair=request('pair')
        pair.update(ticket=ticket['ticket'],key=base64.b64encode(key.public_key().public_numbers().n.to_bytes(256,'big')).decode())
        def prove():
            nonce=t.decode(send(request('challenge'))['challenge'],32)
            self.assertTrue(send(request('attest',**evidence(nonce)))['tpm_verified'])
        with self.assertRaises(ExchangeError):send(pair)
        with self.assertRaises(ExchangeError):send(dict(pair,**evidence(bytes(32))))
        self.assertEqual(self.db.panel(dict(action='show'))['count'],0)
        pair.update(evidence(t.sha(('TID-PAIR2|'+did+'|'+mount+'|'+ticket['ticket']).encode('ascii'))))
        result=send(pair)
        fp=t.fingerprint(dict(id=did,pub=pair['key']),area(ak,True))
        raw=t.sha(('TID-CHECK2|'+fp+'|'+result['salt']).encode('ascii'))
        code='%06d'%(int.from_bytes(raw[:4],'big')%1000000)
        self.assertTrue(result['ek_required'])
        self.assertFalse(self.db.panel(dict(action='overview'))['request'])
        for action in ('open','lease'):
            with self.assertRaises(ExchangeError):send(request(action))
        with self.assertRaises(ExchangeError):send(pair)
        # Isolate the admission state machine. test_pinned_tpm checks real RSA/KDF.
        import guard_factory
        secret=secrets.token_bytes(32)
        with patch('guard_factory.certificate',return_value=(None,False,int(time.time())+86400)), \
             patch('guard_factory.make_credential',return_value=(bytes(328),secret)):
            send(request('ek_begin',ak=t.encode(area(ak,True)),certs=['AA==']*3))
        self.assertFalse(self.db.panel(dict(action='overview'))['request'])
        nonce=t.sha(b'TID-EK1|'+secret+did.encode()+mount.encode()+area(ak,True))
        result=send(request('ek_finish',**evidence(nonce)))
        self.assertTrue(result['ek_verified'])
        self.assertEqual(self.db.panel(dict(action='show'))['code'],code)
        self.assertEqual(self.db.owner(dict(action='list'),{})['devices'][0]['check_code'],code)
        self.assertFalse(send(request('status'))['tpm_verified'])
        with self.assertRaises(ExchangeError):send(pair)
        self.assertEqual(result['approval_until']-result['server_time'],60)
        self.assertTrue(send(request('open'))['wait'])
        if guest:
            display=self.db.panel(dict(action='show'))['device']
            self.assertFalse(display.get('initial_pair'))
            self.decide()
            self.assertFalse(send(request('status'))['remembered'])
            with self.assertRaises(ExchangeError):self.decide('remember')
            send(request('close'))
            mount=secrets.token_hex(16)
            prove()
            with self.assertRaises(ExchangeError):send(request('restore'))
            self.assertTrue(send(request('open'))['wait'])
            return
        self.assertTrue(self.db.panel(dict(action='show'))['device']['initial_pair'])
        if remember:
            row=self.db.panel(dict(action='show'))['device']
            self.db.panel(dict(action='approve',id=did,version=row['version'],remember=True))
            self.assertTrue(send(request('status'))['remembered'])
            self.assertFalse(send(request('open'))['wait'])
            old=send(request('lease'))
            # Resume even if the previous close never reached Guard.
            mount=secrets.token_hex(16)
            self.db=Devices(self.store)
            with self.assertRaises(ExchangeError):send(request('restore'))
            prove()
            self.assertFalse(send(request('restore'))['wait'])
            self.assertFalse(self.db.panel(dict(action='overview'))['request'])
            with self.assertRaises(ExchangeError):self.db.lookup(old['access'])
            with self.db.db(False) as db:
                until=self.db.get(db,did)['until']
            with patch('guard_devices.time.time',return_value=until-210):
                self.assertTrue(send(request('status'))['renew'])
                prove()
                self.assertFalse(send(request('status'))['renew'])
            with patch('guard_devices.time.time',return_value=until+1):
                self.assertTrue(send(request('status'))['tpm_verified'])
                self.assertTrue(send(request('lease'))['access'])
            send(request('close'))
            mount=secrets.token_hex(16)
            prove()
            self.assertTrue(send(request('restore'))['remembered'])
            live=send(request('lease'))
            # A local permission edit must be effective on the next restore.
            row=self.db.panel(dict(action='show'))['device']
            self.db.panel(dict(action='volume_rights',volume='builtin',rights=['upload'],id=did,version=row['version']))
            mount=secrets.token_hex(16)
            prove()
            self.assertTrue(send(request('restore'))['remembered'])
            self.assertEqual(send(request('status'))['rights'],['upload'])
            with self.assertRaises(ExchangeError):self.db.lookup(live['access'])
            live=send(request('lease'))
            self.decide('forget_trust')
            self.assertFalse(send(request('status'))['remembered'])
            with self.assertRaises(ExchangeError):self.db.lookup(live['access'])
            mount=secrets.token_hex(16)
            prove()
            with self.assertRaises(ExchangeError):send(request('restore'))
            self.assertFalse(self.db.panel(dict(action='overview'))['request'])
            self.decide('remember')
            self.assertFalse(send(request('restore'))['wait'])
            self.decide('block')
            with self.assertRaises(ExchangeError):send(request('status'))
            self.decide('approve')
            self.assertFalse(send(request('status'))['remembered'])
            return
        self.decide()
        self.assertFalse(send(request('status'))['remembered'])
        self.assertTrue(send(request('status'))['tpm_verified'])
        self.assertFalse(send(request('open'))['wait'])
        lease=request('lease')
        grant=send(lease)
        self.assertEqual(self.db.lookup(grant['access'])['id'],did)
        with self.assertRaises(ExchangeError): send(lease)
        with self.db.db(False) as db:
            until=self.db.get(db,did)['until']
        with patch('guard_devices.time.time',return_value=grant['expires']-30):
            renewed=send(request('lease'))
            self.assertEqual(renewed['expires'],grant['expires']+270)
        with patch('guard_devices.time.time',return_value=grant['expires']+1):
            with self.assertRaises(ExchangeError): self.db.lookup(grant['access'])
            self.assertEqual(self.db.lookup(renewed['access'])['id'],did)
        with patch('guard_devices.time.time',return_value=until-1):
            final=send(request('lease'))
            live=self.db.lookup(final['access'])
            self.assertTrue(self.db.continuing(live))
        with patch('guard_devices.time.time',return_value=until):
            self.assertFalse(self.db.continuing(live))
            with self.assertRaises(ExchangeError):self.db.lookup(final['access'])
            with self.assertRaises(ExchangeError):send(request('lease'))
        send(request('close'))
        with self.assertRaises(ExchangeError): self.db.lookup(grant['access'])
        mount=secrets.token_hex(16)
        with self.assertRaises(ExchangeError):send(request('open'))
        prove()
        with self.assertRaises(ExchangeError):send(request('restore'))
        self.assertTrue(send(request('open'))['wait'])
        self.decide()
        self.assertTrue(send(request('status'))['tpm_verified'])
        self.assertFalse(send(request('open'))['wait'])
        send(request('close'))
        mount=secrets.token_hex(16)
        prove()
        pending=send(request('open'))
        self.assertRegex(pending['code'],r'^[0-9]{6}$')
        self.assertEqual(self.db.panel(dict(action='show'))['code'],pending['code'])
        self.assertEqual(send(request('open'))['code'],pending['code'])
        original=mount
        mount=secrets.token_hex(16)
        prove()
        with self.assertRaises(ExchangeError):send(request('open'))
        mount=original
        self.assertEqual(pending['approval_until']-pending['server_time'],60)
        with patch('guard_devices.time.time',return_value=pending['approval_until']):
            self.assertTrue(send(request('open'))['expired'])
            self.assertFalse(self.db.panel({'action':'show'})['request'])
        for decision in ('reject','expire','withdraw','approve','reject'):
            mount=secrets.token_hex(16)
            before=send(request('preferences'))
            mode='confirm'
            rights=['upload','download'] if 'upload' not in before['rights'] else ['download']
            with self.assertRaises(ExchangeError):send(request('settings','auto',rights=rights,revision=before['revision']))
            packet=request('settings',mode,rights=rights,revision=before['revision'])
            with self.assertRaises(ExchangeError):send(packet)
            prove()
            pending=send(packet)
            self.assertEqual(pending['approval_until']-pending['server_time'],60)
            show=self.db.panel({'action':'show'})
            self.assertEqual(show['change'],dict(mode=mode,rights=sorted(rights)))
            self.assertEqual(show['code'],pending['code'])
            self.assertTrue(self.db.panel(dict(action='overview'))['request'])
            self.assertTrue(send(request('decision'))['wait'])
            for k in ('rights','mode'):self.assertEqual(send(request('preferences'))[k],before[k])
            if decision=='expire':
                with patch('guard_devices.time.time',return_value=pending['approval_until']):
                    self.assertTrue(send(request('decision'))['expired'])
                    with self.assertRaises(ExchangeError):
                        self.db.panel(dict(action='approve',id=did,version=show['device']['version']))
            elif decision=='withdraw':
                self.assertEqual(send(request('withdraw'))['outcome'],'reject')
            else:
                self.decide(decision)
                self.assertEqual(send(request('decision'))['outcome'],decision)
            after=send(request('preferences'))
            self.assertEqual(after['rights'],sorted(rights) if decision=='approve' else before['rights'])
            self.assertEqual(after['mode'],mode if decision=='approve' else before['mode'])
        self.decide('revoke')
        with self.assertRaises(ExchangeError): send(request('lease'))

    @unittest.skipUnless(__import__('importlib.util').util.find_spec('botocore'),'install botocore to run S3 integration')
    def test_http(self):
        from botocore.auth import S3SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials
        @contextlib.contextmanager
        def db():
            with contextlib.closing(sqlite3.connect(self.root/'test.db')) as conn:
                conn.row_factory=sqlite3.Row
                yield conn
        self.store._locked=db
        volumes=types.SimpleNamespace(describe=lambda:{'volumes':[dict(id=k,available=True) for k in self.dirs]})
        app=S3Application(self.store,'unused',volume_registry=volumes)
        cfg=dict(endpoint='https://127.0.0.1',access_key=secrets.token_hex(12),secret_key=secrets.token_hex(24),bucket='storage')
        app.config=lambda:cfg
        http=S3Server(('127.0.0.1',0),app)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        base='http://127.0.0.1:'+str(http.server_port)
        key=self.phone()
        signer=S3SigV4Auth(Credentials(key['access'],key['secret']),'s3','us-east-1')
        def check(method,path,expected):
            request=AWSRequest(method=method,url=base+path,data=b'')
            signer.add_auth(request)
            try:
                reply=urlopen(Request(base+path,method=method,headers=dict(request.headers),data=b''),timeout=4)
            except HTTPError as e:reply=e
            with reply:
                raw=reply.read()
                self.assertEqual(reply.status,expected,raw[:200])
                return raw.decode()
        self.assertNotIn('storage',check('GET','/',200))
        path='/kvm?delimiter=%2F&prefix=Portable%20KVM%2F'
        listing=check('GET',path,200)
        self.assertIn('Portable KVM/KVM/',listing)
        self.assertNotIn('Диски подключённого ПК',listing)
        listing=check('GET',path+'KVM%2F',200)
        self.assertIn('Встроенный',listing)
        self.assertNotIn('SD-',listing)
        if os.environ.get('TID_RCLONE_TEST'):
            env={k:v for k,v in os.environ.items() if not k.startswith(('AWS_','RCLONE_'))}
            env.update(RCLONE_S3_ACCESS_KEY_ID=key['access'],RCLONE_S3_SECRET_ACCESS_KEY=key['secret'])
            # The USB root can coexist with a same-named object. Avoid a
            # speculative HEAD which can cause mount to return ErrorIsFile.
            head=[]
            from exchange_s3 import S3Handler
            original=S3Handler._headers
            def record(handler,status,*a,**kw):
                if handler.command=='HEAD':head.append(handler.path)
                return original(handler,status,*a,**kw)
            with patch.object(S3Handler,'_headers',record):
                proc=subprocess.run([os.environ['TID_RCLONE_TEST'],'lsf',':s3:kvm/Portable KVM/KVM/','--config','NUL' if os.name=='nt' else os.devnull,
                    '--s3-endpoint',base,'--s3-force-path-style','--s3-no-check-bucket','--s3-directory-markers','--s3-sign-accept-encoding=false',
                    '--s3-provider','Other','--retries','1','--low-level-retries','1'],
                    env=env,capture_output=True,timeout=12)
            self.assertEqual(head,[])
            self.assertEqual(proc.returncode,0,proc.stderr[-260:])
            self.assertIn('Встроенный',proc.stdout.decode())
            # Reading timestamps in Explorer used to cost one WAN HEAD per file.
            # Exercise the real listing handler and the flag used by TID Drive.
            source=(ROOT/'windows'/'TIDDrive.cs').read_text('utf-8-sig')
            mount=source.split('static Process StartDrive(',1)[1].split('var start=',1)[0]
            self.assertIn(' --use-server-modtime ',mount)
            self.assertNotIn('--s3-no-head',mount)
            rows=[dict(id=str(n),path=f'item{n}.txt',type='file',size=n,mtime=1700000000)
                  for n in range(32)]
            disk=types.SimpleNamespace(explorer=lambda *a,**kw:dict(entries=rows,total=len(rows)))
            volumes.resolve=lambda key,**kw: types.SimpleNamespace(id=key,generation=None,store=disk)
            with patch.object(S3Handler,'_headers',record):
                proc=subprocess.run([os.environ['TID_RCLONE_TEST'],'lsjson','--no-mimetype',
                    ':s3:kvm/Portable KVM/KVM/Встроенный накопитель/','--config','NUL' if os.name=='nt' else os.devnull,
                    '--s3-endpoint',base,'--s3-force-path-style','--s3-no-check-bucket',
                    '--s3-directory-markers','--s3-sign-accept-encoding=false','--use-server-modtime',
                    '--s3-provider','Other','--retries','1','--low-level-retries','1'],
                    env=env,capture_output=True,timeout=12)
            self.assertEqual(proc.returncode,0,proc.stderr[-260:])
            listed=json.loads(proc.stdout)
            self.assertEqual({x['Name']:x['Size'] for x in listed},{x['path']:x['size'] for x in rows})
            from datetime import datetime
            self.assertTrue(all(datetime.fromisoformat(x['ModTime'].replace('Z','+00:00')).timestamp()==1700000000
                                for x in listed))
            self.assertEqual(head,[])
        for method,path2 in [('GET','/storage'),('DELETE','/kvm/a'),('PUT','/kvm/a'),('PUT','/kvm/a/'),('POST','/kvm?delete'),('POST','/kvm/a?uploads')]:
            check(method,path2,403)
        self.db.owner({'action':'disable_legacy'},{})
        with self.assertRaises(ExchangeError): self.db.lookup(cfg['access_key'],True)
        self.decide('revoke')
        check('GET',path,403)
        # A separate loopback listener behind the USB TLS proxy. Neither
        # a public request nor a different peer is a USB connection.
        peer='192.168.9.2'
        def usb_request(action,expected,**values):
            req=Request(base+'/tid/device',data=json.dumps(dict(values,action=action)).encode(),
                headers={'Content-Type':'application/json','X-TID-Client':peer})
            try:reply=urlopen(req,timeout=4)
            except HTTPError as e:reply=e
            with reply:
                self.assertEqual(reply.status,expected)
                if expected==200:return json.load(reply)
        usb_request('usb_begin',403,name='Host')
        http.usb_peer='192.168.9.3'
        usb_request('usb_begin',403,name='Host')
        http.usb_peer=peer
        ticket=usb_request('usb_begin',200,name='Host')
        self.assertTrue(usb_request('usb_claim',200,**ticket)['wait'])
        self.decide()
        credential=usb_request('usb_claim',200,**ticket)
        signer=S3SigV4Auth(Credentials(credential['access'],credential['secret']),'s3','us-east-1')
        check('GET',path,403)
        query=path+'KVM%2F'
        http.usb_authority='192.168.9.1:28503'
        def usb_listing(authority):
            request=AWSRequest(method='GET',url='https://'+authority+query,data=b'')
            signer.add_auth(request)
            return Request(base+query,headers={**dict(request.headers),'Host':authority,'X-TID-Client':peer})
        for wrong in ('127.0.0.1','192.168.9.1:28502'):
            with self.assertRaises(HTTPError) as denied:urlopen(usb_listing(wrong),timeout=4)
            self.assertEqual(denied.exception.code,403)
            denied.exception.close()
        req=usb_listing(http.usb_authority)
        with urlopen(req,timeout=4) as response:
            data=response.read().decode()
            self.assertIn('Встроенный',data)
            self.assertIn('SD-',data)
        if os.environ.get('TID_RCLONE_TEST'):
            # Separate loopback fixture for the USB listener. Keep the public
            # hostname deliberately different, as on a physical NanoKVM.
            cfg['endpoint']='https://storage.example.invalid'
            http.usb_authority=base.split('://',1)[1]
            env.update(RCLONE_S3_ACCESS_KEY_ID=credential['access'],RCLONE_S3_SECRET_ACCESS_KEY=credential['secret'])
            proc=subprocess.run([os.environ['TID_RCLONE_TEST'],'lsf',':s3:kvm/Portable KVM/KVM/','--config','NUL' if os.name=='nt' else os.devnull,
                '--s3-endpoint',base,'--s3-force-path-style','--s3-no-check-bucket','--s3-directory-markers',
                '--s3-sign-accept-encoding=false','--s3-provider','Other','--header','X-TID-Client: '+peer,
                '--retries','1','--low-level-retries','1'],env=env,capture_output=True,timeout=12)
            self.assertEqual(proc.returncode,0,proc.stderr[-260:])
            self.assertIn('Встроенный',proc.stdout.decode())
            self.assertIn('SD-',proc.stdout.decode())
        http.usb_peer=None
        with self.assertRaises(HTTPError) as denied:urlopen(req,timeout=4)
        self.assertEqual(denied.exception.code,403)
        denied.exception.close()
