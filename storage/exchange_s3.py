"""Authenticated legacy storage and multi-volume S3 adapters for NanoKVM.

No network credentials, request paths, object names or headers are logged.
The listener must stay on loopback behind the explicitly configured HTTPS
Cloudflare Tunnel. The owner UI is the only credential-reveal interface.
"""
import argparse
import base64
from contextlib import contextmanager, nullcontext
import datetime as dt
import email.utils
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import sys
import threading
import time
from urllib.parse import urlsplit, parse_qsl, quote, unquote_to_bytes
import xml.etree.ElementTree as ET
import zlib

from exchange_core import ExchangeError, fail, open_regular, syncdir, BLOCK
from exchange_tree import TreeExchange, keyname, parent, basename

NS='http://s3.amazonaws.com/doc/2006-03-01/'
MAX_BODY=95*1024*1024
MAX_XML=2*1024*1024
EMPTY_SHA=hashlib.sha256(b'').hexdigest()
EMPTY_MD5=hashlib.md5(b'').hexdigest()
SUPPORTED_CHECKSUMS={'x-amz-checksum-sha256','x-amz-checksum-sha1','x-amz-checksum-crc32'}


class S3Error(Exception):
    def __init__(self,code,message,status=400):
        super().__init__(message); self.code,self.status=code,status


def error(code,message,status=400): raise S3Error(code,message,status)
def xmlroot(name): return ET.Element(name,{'xmlns':NS})
def child(node,name,text=None):
    e=ET.SubElement(node,name)
    if text is not None: e.text=str(text)
    return e

def xmlbytes(node): return ET.tostring(node,encoding='utf-8',xml_declaration=True)
def iso(ts): return dt.datetime.fromtimestamp(ts,dt.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def _sign(key,text): return hmac.new(key,text.encode('utf-8'),hashlib.sha256).digest()
def _q(value): return quote(value,safe='-_.~')
def _decode(value):
    try: return unquote_to_bytes(value).decode('utf-8','strict')
    except (UnicodeError,ValueError): error('InvalidURI','Invalid UTF-8 object key')


def check_conditions(info,headers,*,prefix='',read=False):
    """Evaluate S3/HTTP preconditions against one immutable metadata snapshot.

    Writers invoke this while holding the publication lock, so the checked
    ETag and the object being replaced cannot diverge under concurrent PUTs.
    """
    def value(name):
        values=headers.get_all(prefix+name,[])
        if len(values)>1: error('InvalidRequest','Duplicate conditional header')
        return values[0] if values else None
    def matches(raw):
        if raw=='*': return info is not None
        tokens=[x.strip() for x in raw.split(',')]
        if not tokens or any(not re.fullmatch(r'(?:W/)?"[^"\r\n]*"',x) for x in tokens): error('InvalidArgument','Invalid ETag condition')
        return info is not None and '"'+info['etag']+'"' in tokens
    match,none=value('if-match'),value('if-none-match')
    unmodified,modified=value('if-unmodified-since'),value('if-modified-since')
    if match is not None and not matches(match): error('PreconditionFailed','ETag precondition failed',412)
    if none is not None and matches(none):
        if read: return False
        error('PreconditionFailed','ETag precondition failed',412)
    def timestamp(raw):
        try:
            parsed=email.utils.parsedate_to_datetime(raw)
            if parsed.tzinfo is None: parsed=parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.timestamp()
        except (ValueError,TypeError,OverflowError): error('InvalidArgument','Invalid conditional date')
    if unmodified is not None and match is None and (info is None or int(info['mtime'])>timestamp(unmodified)):
        error('PreconditionFailed','Modification date precondition failed',412)
    if modified is not None and none is None and (info is None or int(info['mtime'])<=timestamp(modified)):
        if read: return False
        error('PreconditionFailed','Modification date precondition failed',412)
    return True

def load_config(path):
    p=Path(path); fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>16384:
            raise ValueError('Unsafe S3 configuration permissions or size')
        raw=os.read(fd,16385)
    finally: os.close(fd)
    cfg=json.loads(raw)
    if not isinstance(cfg,dict) or not re.fullmatch(r'[A-Za-z0-9]{16,128}',cfg.get('access_key','')) or len(cfg.get('secret_key',''))<32:
        raise ValueError('Invalid S3 credentials configuration')
    endpoint=urlsplit(cfg.get('endpoint',''))
    if endpoint.scheme!='https' or not endpoint.hostname or endpoint.path not in {'','/'} or endpoint.query or endpoint.fragment or endpoint.username:
        raise ValueError('S3 endpoint must be one HTTPS origin')
    if cfg.get('bucket')!='storage': raise ValueError('Only the storage bucket is supported')
    return cfg


def owner_config(path,reveal=False):
    if not path or not Path(path).exists(): return {'configured':False}
    cfg=load_config(path)
    result={'configured':bool(cfg.get('enabled',True)),'endpoint':cfg['endpoint'].rstrip('/'),'bucket':cfg['bucket'],'region':cfg.get('region','us-east-1'),'key_id':cfg['access_key']}
    if reveal: result['secret']=cfg['secret_key']
    return result


from guard_devices import Devices, client_ip

def authenticate(method,target,headers,cfg,now=None,devices=None,*,usb=False):
    """Strict SigV4 header/presigned authentication; returns body hash context."""
    if not cfg.get('enabled',True): error('AccessDenied','Access denied',403)
    now=time.time() if now is None else now
    if len(target)>16384 or any(ord(c)<32 for c in target): error('InvalidURI','Invalid request target')
    parsed=urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment: error('InvalidURI','Origin-form request required')
    hosts=headers.get_all('Host',[])
    if len(hosts)!=1: error('AccessDenied','Access denied',403)
    try: hostname=urlsplit('//'+hosts[0]).hostname
    except ValueError: error('AccessDenied','Access denied',403)
    allowed={urlsplit(cfg['endpoint']).hostname,*cfg.get('allowed_hosts',[])}
    if hostname not in allowed: error('AccessDenied','Access denied',403)
    query=parse_qsl(parsed.query,keep_blank_values=True,strict_parsing=False)
    auths=headers.get_all('Authorization',[])
    presigned=any(k=='X-Amz-Algorithm' for k,v in query)
    q={}
    for k,v in query:
        if k.startswith('X-Amz-'):
            if k in q: error('AccessDenied','Access denied',403)
            q[k]=v
    if presigned:
        if auths or method not in {'GET','HEAD'} or q.get('X-Amz-Algorithm')!='AWS4-HMAC-SHA256': error('AccessDenied','Access denied',403)
        credential=q.get('X-Amz-Credential',''); signed=q.get('X-Amz-SignedHeaders',''); signature=q.get('X-Amz-Signature',''); amzdate=q.get('X-Amz-Date','')
        try: expires=int(q.get('X-Amz-Expires',''))
        except ValueError: error('AccessDenied','Access denied',403)
        if not 1<=expires<=604800: error('AccessDenied','Access denied',403)
        payload='UNSIGNED-PAYLOAD'
    else:
        if len(auths)!=1: error('AccessDenied','Access denied',403)
        match=re.fullmatch(r'AWS4-HMAC-SHA256\s+Credential=([^,\s]+),\s*SignedHeaders=([^,\s]+),\s*Signature=([a-fA-F0-9]{64})',auths[0])
        if not match: error('AccessDenied','Access denied',403)
        credential,signed,signature=match.groups()
        dates=headers.get_all('x-amz-date',[])
        if len(dates)!=1: error('AccessDenied','Access denied',403)
        amzdate=dates[0]
        payloads=headers.get_all('x-amz-content-sha256',[])
        if len(payloads)>1: error('AccessDenied','Access denied',403)
        payload=payloads[0] if payloads else EMPTY_SHA if method in {'GET','HEAD','DELETE'} else 'UNSIGNED-PAYLOAD'
    try:
        stamp=dt.datetime.strptime(amzdate,'%Y%m%dT%H%M%SZ').replace(tzinfo=dt.timezone.utc).timestamp()
    except ValueError: error('AccessDenied','Access denied',403)
    if stamp-now>900 or (now-stamp>(expires if presigned else 900)): error('RequestTimeTooSkewed','Request timestamp outside permitted window',403)
    parts=credential.split('/')
    if len(parts)!=5 or parts[1]!=amzdate[:8] or parts[2]!=cfg.get('region','us-east-1') or parts[3:]!=['s3','aws4_request']:
        error('AuthorizationHeaderMalformed','Invalid credential scope',400)
    access,date,region,service,terminal=parts
    names=signed.split(';')
    if names!=sorted(set(names)) or 'host' not in names or any(not re.fullmatch(r'[a-z0-9-]+',n) for n in names) or (not presigned and 'x-amz-date' not in names):
        error('AccessDenied','Access denied',403)
    canonical_headers=[]
    for name in names:
        values=headers.get_all(name,[])
        if not values or len(values)>1: error('AccessDenied','Access denied',403)
        canonical_headers.append(name+':'+re.sub(r'\s+',' ',values[0].strip())+'\n')
    for name in headers.keys():
        n=name.lower()
        if n.startswith('x-amz-') and n not in names and n not in {'x-amz-content-sha256','x-amz-user-agent'}:
            error('AccessDenied','Unsigned Amazon header',403)
    if headers.get('x-amz-security-token') is not None or 'X-Amz-Security-Token' in q:
        error('InvalidToken','Session tokens are not supported',403)
    if not re.fullmatch('[a-fA-F0-9]{64}',signature): error('AccessDenied','Access denied',403)
    if not (re.fullmatch('[a-f0-9]{64}',payload) or payload in {'UNSIGNED-PAYLOAD','STREAMING-AWS4-HMAC-SHA256-PAYLOAD','STREAMING-UNSIGNED-PAYLOAD-TRAILER'}):
        error('NotImplemented','Unsupported streaming signature format',501)
    canonical_uri=quote(_decode(parsed.path or '/'),safe='/-_.~')
    canonical_query='&'.join(k+'='+v for k,v in sorted((_q(k),_q(v)) for k,v in query if not (presigned and k=='X-Amz-Signature')))
    canonical='\n'.join([method,canonical_uri,canonical_query,''.join(canonical_headers),signed,payload])
    scope='/'.join(parts[1:]); sts='AWS4-HMAC-SHA256\n'+amzdate+'\n'+scope+'\n'+hashlib.sha256(canonical.encode()).hexdigest()
    actual_access=hmac.compare_digest(access,cfg['access_key'])
    device=None
    if devices is not None:
        device=devices.lookup(access,legacy=actual_access,usb=usb)
        if device:
            cfg=dict(secret_key=device.pop('secret'))
            actual_access=True
    secret=cfg['secret_key'] if actual_access else '0'*len(cfg['secret_key'])
    signing=_sign(_sign(_sign(_sign(('AWS4'+secret).encode(),date),region),'s3'),'aws4_request')
    expected=hmac.new(signing,sts.encode(),hashlib.sha256).hexdigest()
    if not actual_access or not hmac.compare_digest(expected,signature.lower()): error('SignatureDoesNotMatch','Signature verification failed',403)
    return {'access_key':access,'device':device,'payload_hash':payload,'signature':signature.lower(),'signing_key':signing,'amz_date':amzdate,'scope':scope,'query':query,'path':_decode(parsed.path or '/')}


class LimitedReader:
    def __init__(self,raw,length): self.raw,self.remaining=raw,length
    def read(self,n):
        n=min(n,self.remaining)
        if not n: return b''
        data=self.raw.read(n)
        if len(data)!=n: error('IncompleteBody','Request body was interrupted')
        self.remaining-=n; return data
    def readline(self,limit=16384):
        value=bytearray()
        while len(value)<=limit:
            c=self.read(1)
            if not c: break
            value.extend(c)
            if value.endswith(b'\r\n'): return bytes(value)
        error('InvalidRequest','Invalid chunk framing')


class ChunkedReader:
    def __init__(self,raw): self.raw,self.left,self.done,self.total=raw,0,False,0
    def _line(self):
        line=self.raw.readline(16385)
        if len(line)>16384 or not line.endswith(b'\r\n'): error('InvalidRequest','Invalid chunk framing')
        return line
    def read(self,n):
        if self.done: return b''
        if self.left==0:
            line=self._line(); size=line.split(b';',1)[0].strip()
            if not re.fullmatch(b'[0-9a-fA-F]{1,16}',size): error('InvalidRequest','Invalid chunk framing')
            self.left=int(size,16)
            if self.left==0:
                for _ in range(32):
                    if self._line()==b'\r\n': self.done=True; return b''
                error('InvalidRequest','Too many trailers')
            self.total+=self.left
            if self.total>MAX_BODY+1024*1024: error('EntityTooLarge','Use multipart upload with smaller parts',413)
        take=min(n,self.left); data=self.raw.read(take)
        if len(data)!=take: error('IncompleteBody','Request body was interrupted')
        self.left-=take
        if self.left==0 and self.raw.read(2)!=b'\r\n': error('InvalidRequest','Invalid chunk framing')
        return data
    def readline(self,limit=16384):
        value=bytearray()
        while len(value)<=limit:
            c=self.read(1)
            if not c: break
            value.extend(c)
            if value.endswith(b'\r\n'): return bytes(value)
        error('InvalidRequest','Invalid chunk framing')


class MultipartStore:
    def __init__(self,store):
        self.store=store
        with store._locked() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS s3_uploads(id TEXT PRIMARY KEY,key TEXT NOT NULL,actor TEXT NOT NULL,created REAL NOT NULL,state TEXT NOT NULL,content_type TEXT NOT NULL,metadata TEXT NOT NULL,selection TEXT,assembled_bytes INTEGER NOT NULL DEFAULT 0,assembled_index INTEGER NOT NULL DEFAULT 0,assembly_name TEXT,final_sha TEXT,result_json TEXT);
            CREATE TABLE IF NOT EXISTS s3_parts(upload_id TEXT NOT NULL,number INTEGER NOT NULL,path TEXT NOT NULL,size INTEGER NOT NULL,md5 TEXT NOT NULL,sha TEXT NOT NULL,mtime REAL NOT NULL,PRIMARY KEY(upload_id,number));
            CREATE TABLE IF NOT EXISTS s3_diagnostics(id INTEGER PRIMARY KEY AUTOINCREMENT,at REAL NOT NULL,operation TEXT NOT NULL,status INTEGER NOT NULL,error TEXT NOT NULL,body_bytes INTEGER NOT NULL);
            ''')
            cols={r[1] for r in db.execute('PRAGMA table_info(s3_diagnostics)')}
            for name in ('declared_body_bytes','part_count'):
                if name not in cols: db.execute('ALTER TABLE s3_diagnostics ADD COLUMN '+name+' INTEGER NOT NULL DEFAULT 0')
            db.commit()
    @contextmanager
    def locked(self,uid,*,shared=False,part=None):
        if not re.fullmatch('[a-f0-9]{32}',uid): error('NoSuchUpload','Multipart upload does not exist',404)
        path=self.store.locks/('s3mp-'+uid)
        try: fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        except FileNotFoundError: error('NoSuchUpload','Multipart upload does not exist',404)
        pfd=None
        try:
            try: fcntl.flock(fd,(fcntl.LOCK_SH if shared else fcntl.LOCK_EX)|fcntl.LOCK_NB)
            except BlockingIOError: error('OperationAborted','Another operation is in progress',409)
            if part is not None:
                pp=self.store.locks/('s3mp-'+uid+'-'+str(part))
                pfd=os.open(pp,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
                try: fcntl.flock(pfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: error('OperationAborted','This part is already being uploaded',409)
            yield
        finally:
            if pfd is not None: os.close(pfd)
            os.close(fd)
    def row(self,db,uid,key,actor):
        row=db.execute('SELECT * FROM s3_uploads WHERE id=? AND key=? AND actor=?',(uid,key,actor)).fetchone()
        if row is None or row['state']=='aborted': error('NoSuchUpload','Multipart upload does not exist',404)
        return row
    def create(self,key,actor,content_type,metadata):
        key=keyname(key); uid=secrets.token_hex(16)
        fd=os.open(self.store.locks/('s3mp-'+uid),os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600); os.fsync(fd); os.close(fd); syncdir(self.store.locks)
        with self.store._locked() as db:
            self.store._check_parents(db,key)
            db.execute("INSERT INTO s3_uploads(id,key,actor,created,state,content_type,metadata) VALUES(?,?,?,?,'receiving',?,?)",(uid,key,actor,self.store.clock(),content_type,json.dumps(metadata,ensure_ascii=False))); db.commit()
        return uid
    def save_part(self,uid,key,actor,num,path,size,md5,sha):
        with self.store._locked() as db:
            row=self.row(db,uid,key,actor)
            if row['state']!='receiving': error('OperationAborted','Multipart completion has started',409)
            prior=db.execute('SELECT * FROM s3_parts WHERE upload_id=? AND number=?',(uid,num)).fetchone()
            db.execute('INSERT OR REPLACE INTO s3_parts VALUES(?,?,?,?,?,?,?)',(uid,num,Path(path).name,size,md5,sha,self.store.clock())); db.commit()
        if prior: (self.store.staging/prior['path']).unlink(missing_ok=True); syncdir(self.store.staging)
    def parts(self,uid,key,actor):
        with self.store._locked() as db:
            row=self.row(db,uid,key,actor)
            if row['state']!='receiving': error('NoSuchUpload','Multipart upload is not active',404)
            return [dict(r) for r in db.execute('SELECT * FROM s3_parts WHERE upload_id=? ORDER BY number',(uid,))]
    def complete(self,uid,key,actor,selection,*,precondition=None,progress=None):
        heartbeat=progress or (lambda:None)
        encoded=json.dumps(selection,separators=(',',':'))
        with self.locked(uid),self.store.storage_guard():
            with self.store._locked() as db:
                row=self.row(db,uid,key,actor)
                if row['selection'] and row['selection']!=encoded: error('InvalidPart','Completion parts differ from the pending operation')
                if row['state']=='completed': return json.loads(row['result_json'])
                parts={r['number']:dict(r) for r in db.execute('SELECT * FROM s3_parts WHERE upload_id=?',(uid,))}
                selected=[]
                if not selection or len(selection)>10000: error('InvalidPart','No parts selected')
                numbers=[n for n,etag in selection]
                if numbers!=sorted(set(numbers)): error('InvalidPartOrder','Parts must be strictly increasing')
                for n,etag in selection:
                    p=parts.get(n)
                    if not p or not hmac.compare_digest(p['md5'],etag.strip('"')): error('InvalidPart','Part or ETag does not match')
                    selected.append(p)
                if any(p['size']<5*1024*1024 for p in selected[:-1]): error('EntityTooSmall','Every non-final part must be at least 5 MiB')
                total=sum(p['size'] for p in selected)
                mp_etag=hashlib.md5(b''.join(bytes.fromhex(p['md5']) for p in selected)).hexdigest()+'-'+str(len(selected))
                if row['state']=='receiving':
                    assembly='s3-assembly-'+uid
                    try: fd=os.open(self.store.staging/assembly,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                    except FileExistsError:
                        # A crash can leave the empty file durable before the
                        # journal transaction. Only this upload owns its name.
                        fd=open_regular(self.store.staging/assembly,os.O_RDWR)
                        st=os.fstat(fd)
                        if st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o600 or st.st_size or st.st_nlink!=1:
                            os.close(fd); error('InternalError','Multipart assembly requires recovery',500)
                    os.fsync(fd); os.close(fd); syncdir(self.store.staging)
                    db.execute("UPDATE s3_uploads SET state='completing',selection=?,assembly_name=? WHERE id=?",(encoded,assembly,uid)); db.commit()
                    row=self.row(db,uid,key,actor)
                assembly=self.store.staging/row['assembly_name']; index=row['assembled_index']; offset=row['assembled_bytes']; sha=row['final_sha']
            if index<len(selected):
                out=open_regular(assembly,os.O_RDWR)
                try:
                    if os.fstat(out).st_size<offset: error('InternalError','Multipart assembly requires recovery',500)
                    os.ftruncate(out,offset); os.fsync(out); os.lseek(out,offset,os.SEEK_SET)
                    for i,p in enumerate(selected[index:],index):
                        with self.store.reservation(p['size']) as progress:
                            source=open_regular(self.store.staging/p['path']); digest=hashlib.sha256(); md5=hashlib.md5(); received=0
                            try:
                                while received<p['size']:
                                    block=os.read(source,min(BLOCK,p['size']-received))
                                    if not block: error('InvalidPart','Stored part was truncated')
                                    digest.update(block); md5.update(block); view=memoryview(block)
                                    while view:
                                        wrote=os.write(out,view)
                                        if wrote<=0: error('InternalError','Storage short write',500)
                                        view=view[wrote:]
                                    received+=len(block); progress(received); heartbeat()
                                if digest.hexdigest()!=p['sha'] or md5.hexdigest()!=p['md5']: error('InvalidPart','Stored part checksum changed')
                                os.fsync(out)
                            finally: os.close(source)
                            offset+=p['size']
                            with self.store._locked() as db:
                                db.execute('UPDATE s3_uploads SET assembled_index=?,assembled_bytes=? WHERE id=?',(i+1,offset,uid)); db.commit()
                            (self.store.staging/p['path']).unlink(missing_ok=True); syncdir(self.store.staging)
                finally: os.close(out)
            if sha is None:
                fd=open_regular(assembly); digest=hashlib.sha256()
                try:
                    if os.fstat(fd).st_size!=total: error('InvalidPart','Assembled size differs')
                    while True:
                        block=os.read(fd,BLOCK)
                        if not block: break
                        digest.update(block); heartbeat()
                finally: os.close(fd)
                sha=digest.hexdigest()
                with self.store._locked() as db: db.execute('UPDATE s3_uploads SET final_sha=? WHERE id=?',(sha,uid)); db.commit()
            result=self.store.adopt(assembly,key,size=total,sha=sha,etag=mp_etag,content_type=row['content_type'],metadata=json.loads(row['metadata']),actor='s3:'+actor,request_id='mp:'+uid,replace=True,precondition=precondition)
            with self.store._locked() as db:
                db.execute("UPDATE s3_uploads SET state='completed',result_json=? WHERE id=?",(json.dumps(result,ensure_ascii=False),uid)); db.commit()
                leftovers=[r[0] for r in db.execute('SELECT path FROM s3_parts WHERE upload_id=?',(uid,))]
            for name in leftovers: (self.store.staging/name).unlink(missing_ok=True)
            syncdir(self.store.staging)
            return result
    def abort(self,uid,key,actor):
        with self.locked(uid),self.store.storage_guard(),self.store._locked() as db:
            row=self.row(db,uid,key,actor)
            if row['state']=='completed': error('NoSuchUpload','Multipart upload is complete',404)
            prior=db.execute("SELECT 1 FROM uploads WHERE actor=? AND request_id=? AND state IN ('verified','committed')",('s3:'+actor,'mp:'+uid)).fetchone()
            if prior: error('OperationAborted','Object publication is in progress',409)
            paths=[r[0] for r in db.execute('SELECT path FROM s3_parts WHERE upload_id=?',(uid,))]
            if row['assembly_name']: paths.append(row['assembly_name'])
            db.execute("UPDATE s3_uploads SET state='aborted' WHERE id=?",(uid,)); db.commit()
            for name in paths: (self.store.staging/name).unlink(missing_ok=True)
            syncdir(self.store.staging)


class S3Application:
    def __init__(self,store,config_path,*,volume_registry=None):
        self.store,self.config_path=store,str(config_path)
        self.devices=Devices(store)
        self.devices.activity.source='s3'
        self.multipart=MultipartStore(store)
        from exchange_s3_namespace import KVMNamespace
        self.namespace=KVMNamespace(self,volume_registry=volume_registry)
    def config(self): return load_config(self.config_path)
    def authorize(self, method):
        mode = self.store.file_policy()['mode']
        if mode == 'off' or (mode == 'read' and method not in ('GET','HEAD')):
            error('AccessDenied','S3 operation disabled by owner',403)
    def record(self,operation,status,code,body,declared=0,part_count=0):
        try:
            with self.store._locked() as db:
                if 200 <= status < 300 or status == 403:
                    self.store.file_event(db,'s3_ok' if status < 300 else 's3_denied')
                db.execute('INSERT INTO s3_diagnostics(at,operation,status,error,body_bytes,declared_body_bytes,part_count) VALUES(?,?,?,?,?,?,?)',(time.time(),operation,status,code,body,declared,part_count))
                db.execute('DELETE FROM s3_diagnostics WHERE id < (SELECT COALESCE(MAX(id),0)-100 FROM s3_diagnostics)'); db.commit()
        except Exception: pass
    def close(self): pass


class S3Server(ThreadingHTTPServer):
    usb_peer=None
    usb_authority=None
    daemon_threads=True
    allow_reuse_address=True
    request_queue_size=16
    def __init__(self,address,app):
        self.app,self.slots=app,threading.BoundedSemaphore(8)
        super().__init__(address,S3Handler)
    def process_request(self,request,address):
        if not self.slots.acquire(False): self.close_request(request); return
        try: super().process_request(request,address)
        except BaseException: self.slots.release(); raise
    def process_request_thread(self,request,address):
        try: super().process_request_thread(request,address)
        finally: self.slots.release()
    def handle_error(self,*args): pass


class S3Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'; server_version='NanoKVM-S3'; sys_version=''
    def log_message(self,*args): pass
    def setup(self): super().setup(); self.connection.settimeout(45)
    @property
    def app(self): return self.server.app
    def _usb(self):
        # Chosen by the receiving socket, never by a header on the internet listener.
        peer=self.server.usb_peer
        if peer is not None and (self.client_address[0]!='127.0.0.1' or
                self.headers.get_all('X-TID-Client',[])!=[peer]):
            error('AccessDenied','USB client required',403)
        return peer is not None
    def _authenticate(self,cfg):
        usb=self._usb()
        if usb:
            # The USB client signs the local host:port. Do not add that address
            # to the Internet listener or rewrite a signed header in the proxy.
            authority=self.server.usb_authority
            if not authority or self.headers.get_all('Host',[])!=[authority]:
                error('AccessDenied','Unexpected USB host',403)
            cfg=dict(cfg,endpoint='https://'+authority,allowed_hosts=[])
        return authenticate(self.command,self.path,self.headers,cfg,devices=self.app.devices,usb=usb)
    def handle_expect_100(self):
        try:
            cfg=self.app.config()
            self.auth=self._authenticate(cfg)
            self.app.authorize(self.command)
            self._framing()
            self.send_response_only(100); self.end_headers(); return True
        except (S3Error,ExchangeError,ValueError,OSError) as exc:
            self._send_error(exc); return False
    def _headers(self,status,*,length=0,content_type='application/xml',extra=None):
        self.response_started=True; self.status=status; self.send_response(status)
        if length is not None: self.send_header('Content-Length',str(length))
        self.send_header('Content-Type',content_type)
        self.send_header('Cache-Control','no-store, private'); self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('x-amz-request-id',self.request_id); self.send_header('x-amz-id-2',self.request_id)
        self.send_header('Connection','close'); self.close_connection=True
        for k,v in (extra or {}).items(): self.send_header(k,str(v))
        self.end_headers()
    def _xml(self,node,status=200,extra=None):
        raw=xmlbytes(node); self._headers(status,length=len(raw),extra=extra)
        if self.command!='HEAD': self.wfile.write(raw)
    def _send_error(self,exc):
        if not hasattr(self,'request_id'): self.request_id=secrets.token_hex(12)
        if isinstance(exc,S3Error): code,status,message=exc.code,exc.status,str(exc)
        elif isinstance(exc,ExchangeError):
            maps={'forbidden':('AccessDenied',403),'unavailable':('NoSuchKey',404),'invalid_name':('InvalidObjectName',400),'name_exists':('Conflict',409),'insufficient_space':('InsufficientStorage',507),'upload_busy':('OperationAborted',409),'hardware_busy':('SlowDown',503),'hardware_unavailable':('ServiceUnavailable',503),'file_changed':('InternalError',500),'directory_not_empty':('DirectoryNotEmpty',409)}
            maps.update({'volume_unavailable':('ServiceUnavailable',503),'volume_changed':('OperationAborted',409),
                         'volume_read_only':('AccessDenied',403),'volume_unknown':('NoSuchKey',404),
                         'staging_damaged':('InternalError',500),'unsafe_directory':('InternalError',500),
                         'operation_pending':('OperationAborted',409),'unsupported_operation':('NotImplemented',501)})
            code,status=maps.get(exc.code,('InvalidRequest',400)); message=str(exc)
        else: code,status,message='InternalError',500,'Operation could not be completed'
        self.error_code=code; self.close_connection=True
        root=xmlroot('Error'); child(root,'Code',code); child(root,'Message',message); child(root,'RequestId',self.request_id)
        if getattr(self,'response_started',False):
            if getattr(self,'streaming_xml',False):
                try: self.wfile.write(ET.tostring(root,encoding='utf-8')); self.wfile.flush()
                except OSError: pass
            return
        self.status=status
        try: self._xml(root,status)
        except OSError: pass
    def _framing(self):
        lengths=self.headers.get_all('Content-Length',[]); encodings=self.headers.get_all('Transfer-Encoding',[])
        if (lengths and encodings) or len(lengths)>1 or len(encodings)>1: error('InvalidRequest','Ambiguous body framing')
        if encodings and encodings[0].strip().lower()!='chunked': error('NotImplemented','Unsupported transfer encoding',501)
        if lengths:
            if not re.fullmatch('[0-9]{1,18}',lengths[0]): error('InvalidRequest','Invalid content length')
            length=int(lengths[0])
        else: length=None if encodings else 0
        if length is not None and length>MAX_BODY+1024*1024: error('EntityTooLarge','Use multipart upload with parts below 95 MiB',413)
        decoded=self.headers.get('x-amz-decoded-content-length')
        if decoded is not None:
            if not re.fullmatch('[0-9]{1,18}',decoded): error('InvalidRequest','Invalid decoded content length')
            decoded=int(decoded)
            if decoded>MAX_BODY: error('EntityTooLarge','Use multipart upload with smaller parts',413)
        elif length is not None and 'aws-chunked' not in self.headers.get('Content-Encoding','').lower():
            decoded=length
        if decoded is not None and decoded>MAX_BODY: error('EntityTooLarge','Use multipart upload with smaller parts',413)
        self.declared_body_bytes=decoded if decoded is not None else -1
        return length,decoded,bool(encodings)
    def _body_blocks(self):
        length,decoded,chunked=self._framing()
        source=ChunkedReader(self.rfile) if chunked else LimitedReader(self.rfile,length)
        aws='aws-chunked' in self.headers.get('Content-Encoding','').lower()
        self.trailers={}; count=0
        if aws:
            if self.auth['payload_hash'] not in {'STREAMING-AWS4-HMAC-SHA256-PAYLOAD','STREAMING-UNSIGNED-PAYLOAD-TRAILER'}: error('InvalidRequest','Invalid AWS chunked signature mode')
            previous=self.auth['signature']
            while True:
                line=source.readline()
                match=re.fullmatch(b'([0-9a-fA-F]{1,16})(?:;chunk-signature=([0-9a-fA-F]{64}))?\r\n',line)
                if not match: error('InvalidRequest','Invalid AWS chunk framing')
                size=int(match[1],16); signature=match[2]; left=size; digest=hashlib.sha256()
                if count+size>MAX_BODY: error('EntityTooLarge','Use smaller multipart parts',413)
                while left:
                    block=source.read(min(BLOCK,left))
                    if not block: error('IncompleteBody','AWS chunk was interrupted')
                    left-=len(block); count+=len(block); self.body_bytes=count; digest.update(block); yield block
                if size and b''.join(source.read(1) for _ in range(2))!=b'\r\n': error('InvalidRequest','Invalid AWS chunk separator')
                if self.auth['payload_hash']=='STREAMING-AWS4-HMAC-SHA256-PAYLOAD':
                    sts='\n'.join(['AWS4-HMAC-SHA256-PAYLOAD',self.auth['amz_date'],self.auth['scope'],previous,EMPTY_SHA,digest.hexdigest()])
                    expected=hmac.new(self.auth['signing_key'],sts.encode(),hashlib.sha256).hexdigest()
                    if signature is None or not hmac.compare_digest(expected,signature.decode().lower()): error('SignatureDoesNotMatch','Chunk signature verification failed',403)
                    previous=expected
                if size==0:
                    for _ in range(32):
                        trailer=source.readline()
                        if trailer==b'\r\n': break
                        try: k,v=trailer.decode('ascii').rstrip('\r\n').split(':',1)
                        except (ValueError,UnicodeError): error('InvalidRequest','Invalid checksum trailer')
                        k=k.lower(); v=v.strip()
                        if k in self.trailers or k not in SUPPORTED_CHECKSUMS: error('NotImplemented','Unsupported checksum trailer',501)
                        self.trailers[k]=v
                    else: error('InvalidRequest','Too many checksum trailers')
                    break
            if source.read(1): error('InvalidRequest','Unexpected data after AWS chunks')
        else:
            if self.auth['payload_hash'].startswith('STREAMING-'): error('InvalidRequest','AWS chunked encoding is missing')
            while True:
                block=source.read(BLOCK)
                if not block: break
                count+=len(block); self.body_bytes=count
                if count>MAX_BODY: error('EntityTooLarge','Use smaller multipart parts',413)
                yield block
        if decoded is not None and count!=decoded: error('IncompleteBody','Decoded content length differs')
        self.body_bytes=count
    def _read_body(self,*,to_file=False,limit=MAX_XML):
        length,decoded,chunked=self._framing()
        max_expected=decoded if decoded is not None else MAX_BODY
        if not to_file and max_expected>limit: error('EntityTooLarge','Control request is too large',413)
        for name in self.headers.keys():
            n=name.lower()
            if n.startswith('x-amz-checksum-') and n not in SUPPORTED_CHECKSUMS and n!='x-amz-checksum-type': error('NotImplemented','Unsupported checksum algorithm',501)
        digests={'sha256':hashlib.sha256(),'sha1':hashlib.sha1(),'md5':hashlib.md5()}; crc=0; raw=bytearray(); fd=None; path=None; written=0
        guard=self.app.store.storage_guard() if to_file else nullcontext()
        reserve=self.app.store.reservation(max_expected) if to_file else nullcontext(lambda n:None)
        try:
            with guard,reserve as progress:
                if to_file:
                    path=self.app.store.temporary_path('body'); fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                for block in self._body_blocks():
                    for h in digests.values(): h.update(block)
                    crc=zlib.crc32(block,crc); written+=len(block)
                    if to_file:
                        view=memoryview(block)
                        while view:
                            n=os.write(fd,view)
                            if n<=0: error('InternalError','Storage short write',500)
                            view=view[n:]
                        progress(written)
                        if getattr(self,'lcd_key',''):
                            self.app.devices.activity.update(self.request_id,self.lcd_device.get('name','S3'),self.lcd_key,
                                True,written,decoded,self.lcd_device.get('id',''))
                    else:
                        if written>limit: error('EntityTooLarge','Control request is too large',413)
                        raw.extend(block)
                payload=self.auth['payload_hash']
                if re.fullmatch('[a-f0-9]{64}',payload) and not hmac.compare_digest(payload,digests['sha256'].hexdigest()): error('XAmzContentSHA256Mismatch','Payload hash differs')
                md5=self.headers.get('Content-MD5')
                if md5 and not hmac.compare_digest(md5,base64.b64encode(digests['md5'].digest()).decode()): error('BadDigest','Content-MD5 differs')
                checks={'x-amz-checksum-sha256':base64.b64encode(digests['sha256'].digest()).decode(),'x-amz-checksum-sha1':base64.b64encode(digests['sha1'].digest()).decode(),'x-amz-checksum-crc32':base64.b64encode((crc&0xffffffff).to_bytes(4,'big')).decode()}
                declared=set(x.strip().lower() for x in self.headers.get('x-amz-trailer','').split(',') if x.strip())
                if declared!=set(self.trailers): error('InvalidRequest','Checksum trailers differ from declaration')
                for name,expected in checks.items():
                    supplied=self.trailers.get(name,self.headers.get(name))
                    if supplied is not None and not hmac.compare_digest(supplied,expected): error('BadDigest','Object checksum differs')
                if fd is not None: os.fsync(fd)
            if path: syncdir(self.app.store.staging)
            return {'path':path,'raw':bytes(raw),'size':written,'sha':digests['sha256'].hexdigest(),'md5':digests['md5'].hexdigest()}
        except BaseException:
            if path: path.unlink(missing_ok=True)
            raise
        finally:
            if fd is not None: os.close(fd)
    def _metadata(self):
        content_type=self.headers.get('Content-Type','application/octet-stream')
        metadata={k.lower()[11:]:v for k,v in self.headers.items() if k.lower().startswith('x-amz-meta-')}
        if len(metadata)>64 or sum(len(k)+len(v) for k,v in metadata.items())>8192 or any('\r' in v or '\n' in v for v in [content_type,*metadata.values()]): error('InvalidRequest','Invalid object metadata')
        return content_type,metadata
    def _query(self):
        q={}
        for k,v in self.auth['query']:
            if k in q: error('InvalidRequest','Duplicate query parameter')
            q[k]=v
        return q
    def _parse_xml(self,raw):
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): error('MalformedXML','XML declarations are not accepted')
        try: return ET.fromstring(raw)
        except (ET.ParseError,RecursionError): error('MalformedXML','Invalid XML document')
    def _find_text(self,node,name):
        return next((e.text or '' for e in node.iter() if e.tag.rsplit('}',1)[-1]==name),'')
    def _complete(self,uid,key,actor,selected,bucket,cfg):
        # Complete can take minutes on the KVM SD card. Start an ordinary XML
        # document once work lasts eight seconds, then keep the HTTPS tunnel
        # alive with XML whitespace. The durable operation continues even when
        # the caller disconnects; a retry returns its cached completion.
        last=time.monotonic(); disconnected=False
        def heartbeat():
            nonlocal last,disconnected
            if disconnected or time.monotonic()-last<8: return
            try:
                if not self.response_started:
                    self._headers(200,length=None); self.streaming_xml=True
                    self.wfile.write(b'<?xml version="1.0" encoding="utf-8"?>\n')
                self.wfile.write(b' '); self.wfile.flush(); last=time.monotonic()
            except OSError: disconnected=True
        result=self.app.multipart.complete(uid,key,actor,selected,precondition=lambda info:check_conditions(info,self.headers),progress=heartbeat)
        root=xmlroot('CompleteMultipartUploadResult'); child(root,'Location',cfg['endpoint'].rstrip('/')+'/'+bucket+'/'+quote(key,safe='/')); child(root,'Bucket',bucket); child(root,'Key',key); child(root,'ETag','"'+result['etag']+'"')
        if self.response_started:
            if not disconnected: self.wfile.write(ET.tostring(root,encoding='utf-8')); self.wfile.flush()
        else: self._xml(root)
    def _serve_object(self,key):
        if key.endswith('/'):
            directory=keyname(key,directory=True)
            if not any(x['path']==directory and x['type']=='directory' for x in self.app.store.all_entries()): error('NoSuchKey','Object does not exist',404)
            self._headers(200,length=0,extra={'ETag':'"'+EMPTY_MD5+'"'}); return
        info=self.app.store.info(key); etag='"'+info['etag']+'"'
        if not check_conditions(info,self.headers,read=True): self._headers(304,extra={'ETag':etag}); return
        start,stop,status=0,info['size'],200
        raw_range=self.headers.get('Range')
        if raw_range and self.headers.get('If-Range',etag)==etag:
            m=re.fullmatch(r'bytes=([0-9]*)-([0-9]*)',raw_range)
            if not m or not any(m.groups()) or info['size']==0: error('InvalidRange','Invalid byte range',416)
            if m[1]: start=int(m[1]); stop=min(stop,int(m[2])+1) if m[2] else stop
            else:
                n=int(m[2]); start=max(0,stop-n)
                if not n: error('InvalidRange','Invalid byte range',416)
            if not 0<=start<stop<=info['size']: error('InvalidRange','Range outside object',416)
            status=206
        extra={'ETag':etag,'Accept-Ranges':'bytes','Last-Modified':email.utils.formatdate(info['mtime'],usegmt=True),'Content-Disposition':"attachment; filename=download; filename*=UTF-8''"+quote(info['name'],safe='')}
        for name,value in info['metadata'].items(): extra['x-amz-meta-'+name]=value
        if status==206: extra['Content-Range']=f'bytes {start}-{stop-1}/{info["size"]}'
        # Authentication is re-read during a stream so local key revocation takes effect.
        original=self.auth['access_key']
        def permitted():
            try:
                self.app.authorize('GET')
                self.app.devices.lookup(original,legacy=True)
                cfg=self.app.config(); return cfg.get('enabled',True) and hmac.compare_digest(cfg['access_key'],original)
            except Exception: return False
        stream=self.app.store.iter_download(object_id=info['id'],start=start,end=start if self.command=='HEAD' else stop,still_authorized=permitted)
        try:
            first=next(stream,b''); self._headers(status,length=stop-start,content_type=info['content_type'],extra=extra)
            if self.command!='HEAD':
                self.app.devices.activity.pump(self,first,stream,key,stop-start,'S3')
        finally: stream.close()
    def _list(self,q,bucket):
        prefix=q.get('prefix',''); delimiter=q.get('delimiter','')
        if delimiter not in {'','/'}: error('InvalidArgument','Only slash delimiter is supported')
        try: max_keys=int(q.get('max-keys','1000'))
        except ValueError: error('InvalidArgument','Invalid max-keys')
        if not 0<=max_keys<=1000: error('InvalidArgument','max-keys must be between 0 and 1000')
        v2=q.get('list-type')=='2'
        marker=q.get('start-after','') if v2 else q.get('marker','')
        token=q.get('continuation-token')
        if token:
            try:
                raw,signature=token.rsplit('.',1); decoded=json.loads(base64.urlsafe_b64decode(raw+'='*((-len(raw))%4)))
                expected=hmac.new(self.app.store.key,b's3-page\0'+raw.encode(),hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected,signature) or decoded[:2]!=[prefix,delimiter]: raise ValueError()
                marker=decoded[2]
            except (ValueError,TypeError,IndexError,json.JSONDecodeError): error('InvalidArgument','Invalid continuation token')
        results={}
        for item in self.app.store.all_entries():
            key=item['path']+('/' if item['type']=='directory' else '')
            if not key.startswith(prefix): continue
            tail=key[len(prefix):]
            if delimiter and '/' in tail:
                p=prefix+tail.split('/',1)[0]+'/'; results[p]=('prefix',p)
            else: results[key]=('file',dict(item,key=key))
        keys=sorted(k for k in results if k>marker); chosen=keys[:max_keys]; truncated=len(keys)>len(chosen)
        root=xmlroot('ListBucketResult'); child(root,'Name',bucket); child(root,'Prefix',prefix); child(root,'MaxKeys',max_keys)
        if delimiter: child(root,'Delimiter',delimiter)
        child(root,'IsTruncated',str(truncated).lower())
        if v2:
            child(root,'KeyCount',len(chosen))
            if token: child(root,'ContinuationToken',token)
            if q.get('start-after'): child(root,'StartAfter',q['start-after'])
        else: child(root,'Marker',marker)
        encoded=q.get('encoding-type')=='url'
        if encoded: child(root,'EncodingType','url')
        for key in chosen:
            kind,item=results[key]
            if kind=='prefix': child(child(root,'CommonPrefixes'),'Prefix',quote(item,safe='/') if encoded else item)
            else:
                c=child(root,'Contents'); child(c,'Key',quote(item['key'],safe='/') if encoded else item['key']); child(c,'LastModified',iso(item['mtime'])); child(c,'ETag','"'+(item.get('etag') or EMPTY_MD5)+'"'); child(c,'Size',item['size']); child(c,'StorageClass','STANDARD')
        if truncated and chosen:
            if v2:
                raw=base64.urlsafe_b64encode(json.dumps([prefix,delimiter,chosen[-1]],ensure_ascii=False,separators=(',',':')).encode()).decode().rstrip('=')
                sig=hmac.new(self.app.store.key,b's3-page\0'+raw.encode(),hashlib.sha256).hexdigest(); child(root,'NextContinuationToken',raw+'.'+sig)
            else: child(root,'NextMarker',chosen[-1])
        self._xml(root)
    def do_GET(self): self._dispatch()
    def do_HEAD(self): self._dispatch()
    def do_PUT(self): self._dispatch()
    def do_POST(self): self._dispatch()
    def do_DELETE(self): self._dispatch()
    def do_OPTIONS(self): self._dispatch()
    def _device_request(self,cfg):
        self.operation='Device'
        self.app.authorize('GET')
        if not cfg.get('enabled',True) or self.headers.get_content_type()!='application/json':
            error('AccessDenied','Access denied',403)
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1:
            error('InvalidRequest','Invalid length')
        length=int(self.headers['Content-Length'])
        if not 0<length<=8192: error('InvalidRequest','Invalid length')
        data=json.loads(self.rfile.read(length))
        if not isinstance(data,dict): error('InvalidRequest','Invalid request')
        if length>4096 and data.get('action')!='ek_begin': error('InvalidRequest','Invalid length')
        if self._usb():
            result=self.app.devices.usb_pair(data,client_ip(self))
        else:
            result=self.app.devices.windows(data,client_ip(self))
        raw=json.dumps(result).encode()
        self._headers(200,length=len(raw),content_type='application/json')
        self.wfile.write(raw)

    def _dispatch(self):
        self.response_started=False; self.request_id=secrets.token_hex(12); self.status=500; self.error_code=''; self.operation='authenticate'; self.body_bytes=0; self.declared_body_bytes=0; self.part_count=0
        try:
            cfg=self.app.config()
            if self.command=='POST' and self.path=='/tid/device':
                return self._device_request(cfg)
            self.auth=self._authenticate(cfg)
            self.app.authorize(self.command)
            self._framing(); q=self._query()
            route=self.auth['path'].lstrip('/'); bucket,sep,key=route.partition('/')
            device=self.auth['device']
            self.lcd_key=key
            self.lcd_device=device or {}

            if device:
                if bucket and bucket!='kvm': error('AccessDenied','Device namespace only',403)
                self.app.devices.seen(device,client_ip(self))
            if not bucket:
                if self.command not in {'GET','HEAD'}: error('MethodNotAllowed','Bucket creation is disabled',405)
                self.operation='ListBuckets'; self._read_body(); root=xmlroot('ListAllMyBucketsResult'); owner=child(root,'Owner'); child(owner,'ID','nanokvm-owner'); child(owner,'DisplayName','NanoKVM'); buckets=child(root,'Buckets')
                for name in (('kvm',) if device else (cfg['bucket'],'kvm')):
                    b=child(buckets,'Bucket'); child(b,'Name',name); child(b,'CreationDate','2026-01-01T00:00:00.000Z')
                self._xml(root); return
            if bucket=='kvm':
                self.app.namespace.dispatch(self,key,q,cfg); return
            if bucket!=cfg['bucket']: error('NoSuchBucket','Bucket does not exist',404)
            if key: keyname(key,directory=key.endswith('/'))
            actor=self.auth['access_key']
            if not key:
                if self.command=='HEAD': self.operation='HeadBucket'; self._read_body(); self._headers(200,extra={'x-amz-bucket-region':cfg.get('region','us-east-1')}); return
                if self.command=='GET':
                    self._read_body()
                    if 'location' in q:
                        self.operation='GetBucketLocation'; root=xmlroot('LocationConstraint'); root.text='' if cfg.get('region','us-east-1')=='us-east-1' else cfg['region']; self._xml(root); return
                    if 'versioning' in q: self.operation='GetBucketVersioning'; self._xml(xmlroot('VersioningConfiguration')); return
                    if 'uploads' in q:
                        self.operation='ListMultipartUploads'; root=xmlroot('ListMultipartUploadsResult'); child(root,'Bucket',bucket); child(root,'IsTruncated','false')
                        with self.app.store._locked() as db: rows=[dict(r) for r in db.execute("SELECT id,key,created FROM s3_uploads WHERE actor=? AND state IN ('receiving','completing') ORDER BY key,id LIMIT 1000",(actor,))]
                        for row in rows:
                            if not row['key'].startswith(q.get('prefix','')): continue
                            u=child(root,'Upload'); child(u,'Key',row['key']); child(u,'UploadId',row['id']); child(u,'Initiated',iso(row['created'])); child(u,'StorageClass','STANDARD')
                        self._xml(root); return
                    self.operation='ListObjectsV2' if q.get('list-type')=='2' else 'ListObjects'; self._list(q,bucket); return
                if self.command=='POST' and 'delete' in q:
                    self.operation='DeleteObjects'; data=self._read_body(); document=self._parse_xml(data['raw']); root=xmlroot('DeleteResult')
                    objects=[e for e in document if e.tag.rsplit('}',1)[-1]=='Object']
                    if len(objects)>1000: error('InvalidRequest','Too many delete objects')
                    for item in objects:
                        k=self._find_text(item,'Key')
                        try: self._delete(k); child(child(root,'Deleted'),'Key',k)
                        except (S3Error,ExchangeError): e=child(root,'Error'); child(e,'Key',k); child(e,'Code','InvalidRequest'); child(e,'Message','Object could not be deleted')
                    self._xml(root); return
                error('MethodNotAllowed','Bucket modification is disabled',405)
            if self.command in {'GET','HEAD'}:
                self._read_body()
                if self.command=='GET' and 'uploadId' in q:
                    self.operation='ListParts'; parts=self.app.multipart.parts(q['uploadId'],key,actor); root=xmlroot('ListPartsResult'); child(root,'Bucket',bucket); child(root,'Key',key); child(root,'UploadId',q['uploadId']); child(root,'IsTruncated','false')
                    for p in parts: e=child(root,'Part'); child(e,'PartNumber',p['number']); child(e,'LastModified',iso(p['mtime'])); child(e,'ETag','"'+p['md5']+'"'); child(e,'Size',p['size'])
                    self._xml(root); return
                self.operation='HeadObject' if self.command=='HEAD' else 'GetObject'; self._serve_object(key); return
            if self.command=='PUT':
                if 'uploadId' in q:
                    self.operation='UploadPart'; self.part_count=1
                    try: num=int(q.get('partNumber',''))
                    except ValueError: error('InvalidArgument','Invalid part number')
                    if not 1<=num<=10000: error('InvalidArgument','Invalid part number')
                    if self.headers.get('x-amz-copy-source'): error('NotImplemented','Multipart copy is not supported; use CopyObject',501)
                    with self.app.multipart.locked(q['uploadId'],shared=True,part=num):
                        with self.app.store._locked() as db:
                            row=self.app.multipart.row(db,q['uploadId'],key,actor)
                            if row['state']!='receiving': error('OperationAborted','Completion has started',409)
                        data=self._read_body(to_file=True)
                        try: self.app.multipart.save_part(q['uploadId'],key,actor,num,data['path'],data['size'],data['md5'],data['sha'])
                        except BaseException: self.app.store.discard_staging(data['path']); raise
                    self._headers(200,extra={'ETag':'"'+data['md5']+'"'}); return
                if self.headers.get('x-amz-copy-source'):
                    self.operation='CopyObject'; self._read_body(); source=_decode(self.headers['x-amz-copy-source']).lstrip('/'); source_bucket,slash,source_key=source.partition('/')
                    if source_bucket!=bucket or not slash or '?' in source_key: error('InvalidArgument','Copy source must be in the storage bucket')
                    info=self.app.store.info(source_key)
                    directive=self.headers.get('x-amz-metadata-directive','COPY')
                    if directive not in {'COPY','REPLACE'}: error('InvalidArgument','Invalid metadata directive')
                    ct,meta=self._metadata()
                    result=self.app.store.copy_object(info['id'],key,replace=True,metadata=meta if directive=='REPLACE' else None,content_type=ct if directive=='REPLACE' else None,precondition=lambda current:check_conditions(current,self.headers),source_precondition=lambda current:check_conditions(current,self.headers,prefix='x-amz-copy-source-'))
                    root=xmlroot('CopyObjectResult'); child(root,'LastModified',iso(result['mtime'])); child(root,'ETag','"'+result['etag']+'"'); self._xml(root); return
                self.operation='PutObject'; ct,meta=self._metadata(); data=self._read_body(to_file=True)
                try:
                    if key.endswith('/'):
                        if data['size']!=0: error('InvalidRequest','Folder marker must be empty')
                        self.app.store.mkdir(key,precondition=lambda info:check_conditions(info,self.headers)); result={'etag':EMPTY_MD5}
                    else:
                        result=self.app.store.adopt(data['path'],key,size=data['size'],sha=data['sha'],etag=data['md5'],content_type=ct,metadata=meta,actor='s3:'+actor,replace=True,precondition=lambda info:check_conditions(info,self.headers))
                    self._headers(200,extra={'ETag':'"'+result['etag']+'"'})
                finally: self.app.store.discard_staging(data['path'])
                return
            if self.command=='POST':
                data=self._read_body()
                if 'uploads' in q:
                    self.operation='CreateMultipartUpload'; ct,meta=self._metadata(); uid=self.app.multipart.create(key,actor,ct,meta); root=xmlroot('InitiateMultipartUploadResult'); child(root,'Bucket',bucket); child(root,'Key',key); child(root,'UploadId',uid); self._xml(root); return
                if 'uploadId' in q:
                    self.operation='CompleteMultipartUpload'; doc=self._parse_xml(data['raw']); selected=[]
                    for partnode in doc:
                        if partnode.tag.rsplit('}',1)[-1]!='Part': continue
                        try: num=int(self._find_text(partnode,'PartNumber'))
                        except ValueError: error('InvalidPart','Invalid part number')
                        selected.append((num,self._find_text(partnode,'ETag')))
                    self.part_count=len(selected)
                    self._complete(q['uploadId'],key,actor,selected,bucket,cfg); return
            if self.command=='DELETE':
                self._read_body()
                if 'uploadId' in q: self.operation='AbortMultipartUpload'; self.app.multipart.abort(q['uploadId'],key,actor)
                else: self.operation='DeleteObject'; self._delete(key)
                self._headers(204); return
            error('NotImplemented','Operation is not supported',501)
        except (S3Error,ExchangeError,ValueError,OSError) as exc: self._send_error(exc)
        except Exception: self._send_error(S3Error('InternalError','Operation could not be completed',500))
        finally:
            self.app.devices.activity.finish(self.request_id)
            self.app.record(self.operation,self.status,self.error_code,self.body_bytes,self.declared_body_bytes,self.part_count)
    def _delete(self,key):
        if key.endswith('/'):
            directory=keyname(key,directory=True)
            try: self.app.store.remove_empty_folder(directory)
            except ExchangeError as exc:
                if exc.code!='directory_not_empty': raise
                # S3 deletes the marker only; children remain accessible.
                with self.app.store._locked() as db: db.execute('DELETE FROM folders WHERE path=?',(directory,)); db.commit()
            return
        try: info=self.app.store.info(key)
        except ExchangeError as exc:
            if exc.code=='unavailable': return
            raise
        self.app.store.manage_path('delete',info['id'],request_id=secrets.token_hex(16))


def serve_host_monitors(devices):
    """Only the local Guard process may resolve an approved host's monitor identity."""
    import pwd, socket, struct, sqlite3, re
    allowed=set()
    for account in ('tid-web','timenti-session-guard'):
        try: allowed.add(pwd.getpwnam(account).pw_uid)
        except KeyError: pass
    if not allowed:return
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener:
        listener.bind('\0tid-host-monitor-v1')
        listener.listen(8)
        while True:
            con,_=listener.accept()
            with con:
                try:
                    con.settimeout(1)
                    uid=struct.unpack('3i',con.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
                    if uid not in allowed:continue
                    did=con.recv(32,socket.MSG_WAITALL).decode('ascii')
                    if not re.fullmatch('[a-f0-9]{32}',did):continue
                    with devices.db(False) as db:
                        row=db.execute("""SELECT h.monitor FROM usb_hosts h JOIN devices d ON h.device=d.id
                            WHERE d.kind='usb' AND d.state='active' AND d.id=?""",(did,)).fetchone()
                    if row:con.sendall(row[0].encode('ascii'))
                except (OSError,ValueError,sqlite3.Error):
                    continue


def main():
    parser=argparse.ArgumentParser(description='NanoKVM local S3 service')
    parser.add_argument('--root',default='/var/lib/timenti-exchange')
    sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('provision'); p.add_argument('--config',required=True); p.add_argument('--endpoint',required=True); p.add_argument('--bucket',default='storage'); p.add_argument('--region',default='us-east-1')
    s=sub.add_parser('serve'); s.add_argument('--config',required=True)
    q=sub.add_parser('status'); q.add_argument('--config',required=True)
    args=parser.parse_args()
    if args.command=='provision':
        target=Path(args.config)
        if target.exists():
            cfg=load_config(target)
            if (cfg['endpoint'].rstrip('/'),cfg['bucket'],cfg.get('region','us-east-1'))!=(args.endpoint.rstrip('/'),args.bucket,args.region): raise SystemExit('Existing S3 configuration differs; refusing overwrite')
            print(json.dumps({'configured':True,'created':False})); return
        endpoint=urlsplit(args.endpoint)
        if endpoint.scheme!='https' or not endpoint.hostname or endpoint.path not in {'','/'} or endpoint.query or endpoint.fragment or endpoint.username or args.bucket!='storage': raise SystemExit('Invalid endpoint/bucket')
        cfg={'endpoint':args.endpoint.rstrip('/'),'bucket':args.bucket,'region':args.region,'listen':'127.0.0.1','port':28502,'reserve_bytes':2*1024**3,'access_key':'NK'+secrets.token_hex(10).upper(),'secret_key':secrets.token_urlsafe(32),'enabled':True}
        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            raw=(json.dumps(cfg,indent=2)+'\n').encode(); view=memoryview(raw)
            while view:
                n=os.write(fd,view)
                if n<=0: raise OSError('Configuration short write')
                view=view[n:]
            os.fsync(fd)
        finally: os.close(fd)
        syncdir(target.parent); print(json.dumps({'configured':True,'created':True})); return
    cfg=load_config(args.config)
    import exchange_usb_guard as coordination
    store=TreeExchange(args.root,reserve_bytes=cfg.get('reserve_bytes',2*1024**3),storage_guard=coordination.usb_activity,download_guard=coordination.usb_activity)
    app=S3Application(store,args.config)
    if args.command=='status':
        with store._locked() as db:
            rows=[dict(r) for r in db.execute('SELECT at,operation,status,error,body_bytes,declared_body_bytes,part_count FROM s3_diagnostics ORDER BY id DESC LIMIT 20')]
            pending=db.execute("SELECT COUNT(*) FROM s3_uploads WHERE state IN ('receiving','completing')").fetchone()[0]
        print(json.dumps({'configured':cfg.get('enabled',True),'pending_multipart':pending,'recent':rows})); return
    host=cfg.get('listen','127.0.0.1')
    if not ipaddress.ip_address(host).is_loopback: raise SystemExit('S3 service must listen only on loopback behind HTTPS Tunnel')
    server=S3Server((host,int(cfg.get('port',28502))),app)
    usb=None
    if os.environ.get('TID_USB_DRIVE_PEER'):
        peer=ipaddress.IPv4Address(os.environ['TID_USB_DRIVE_PEER'])
        if not peer.is_private or peer.is_loopback or peer.is_unspecified:
            raise SystemExit('Expected a private USB client address')
        from exchange_windows import WindowsSetup
        setup=WindowsSetup(store,None,None)
        address=ipaddress.IPv4Address(setup.usb_kvm_ipv4)
        if str(peer)!=setup.usb_host_ipv4 or address==peer or not address.is_private or address.is_loopback or address.is_unspecified:
            raise SystemExit('USB settings do not match the TID Host configuration')
        usb=S3Server(('127.0.0.1',28504),app)
        usb.usb_peer=str(peer)
        usb.usb_authority=str(address)+':28503'
        threading.Thread(target=serve_host_monitors,args=(app.devices,),daemon=True).start()
        threading.Thread(target=usb.serve_forever,daemon=True).start()
    try: server.serve_forever()
    finally:
        if usb is not None:usb.shutdown();usb.server_close()
        server.server_close()
        app.close()


if __name__=='__main__':
    # The namespace implementation imports the protocol helpers. Keep one
    # module/class identity when this file is executed as a service script.
    sys.modules.setdefault('exchange_s3',sys.modules[__name__])
    main()
