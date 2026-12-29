"""Private NanoKVM exchange HTTP adapter. TLS terminates locally or at an explicit proxy.

No access logs, request bodies, authorization values, URLs or exceptions are
printed. Public /s/<token> is one immutable file only; it has no directory route.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import getpass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import threading
import time
from urllib.parse import parse_qs,quote,urlsplit

from exchange_auth import Auth
from exchange_core import Exchange,ExchangeError,fail
from exchange_tree import TreeExchange
from exchange_s3 import owner_config
from exchange_preview import Previews, capabilities as preview_capabilities
from exchange_sd_preview import SDPreviews
from exchange_volumes import VolumeRegistry

MAX_CHUNK=8*1024**2
MAX_JSON=64*1024
COOKIE='nanokvm_exchange'
ASSETS=Path(__file__).with_name('web')
STATUS={'authentication_failed':401,'unauthorized':401,'csrf_failed':403,'origin_denied':403,
        'unknown_upload':404,'unavailable':404,'unknown_grant':404,'invalid_range':416,'forbidden':403,'access_denied':403,
        'rate_limited':429,'chunk_too_large':413,'insufficient_space':507,
        'name_exists':409,'offset_conflict':409,'upload_busy':409,'operation_pending':409,
        'operation_blocked':409,'idempotency_conflict':409,'incomplete_file':409,
        'invalid_state':409,'already_committed':409,'clock_unhealthy':503,
        'public_not_configured':503,'hardware_busy':409,'hardware_unavailable':503,
        'preview_unsupported':415,'preview_too_large':413,'preview_failed':422,
        'preview_busy':429,'preview_timeout':503,'volume_unknown':404,
        'volume_unavailable':503,'volume_changed':409,'volume_read_only':403,
        'unsupported_operation':409,'file_changed':409,'volume_unsupported':415,
        'volume_listing_limit':413,'publication_conflict':409,'file_too_large':413}


def upload_result(value):
    # Native Windows uploads keep the transfer ID separate from the published
    # object ID. Built-in and SD stores still publish under the transfer ID.
    result=value.get('result')
    published_id=result.get('id') if isinstance(result,dict) else None
    return dict(value,file_id=(published_id or value['id']) if value['state']=='committed' else None)


class Application:
    def __init__(self,store,auth,*,allowed_hosts,allowed_origins,public_origin=None,cookie_secure=True,s3_config_path=None,volume_registry=None,guard_only=False):
        self.store,self.auth=store,auth
        if type(guard_only) is not bool:
            raise ValueError('Invalid guard_only')
        self.guard_id = None
        if guard_only:
            self.guard_id = (store.meta / 'guard-token.id').read_text(encoding='ascii').strip()
            if not re.fullmatch('[a-f0-9]{32}', self.guard_id):
                raise ValueError('Invalid Guard identity')
        self.allowed_hosts=set(allowed_hosts); self.allowed_origins=set(allowed_origins)
        self.public_origin=public_origin; self.cookie_secure=cookie_secure
        from guard_devices import Devices
        self.devices=Devices(store)
        self.s3_config_path=s3_config_path
        self.previews=Previews(store)
        self.volumes=volume_registry if volume_registry is not None else VolumeRegistry(store)
        from exchange_windows import WindowsSetup
        self.windows=WindowsSetup(store,self.volumes.hosts,s3_config_path)
        if public_origin:
            parsed=urlsplit(public_origin)
            if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {'','/'} or parsed.query or parsed.fragment:
                fail('invalid_origin','Публичная ссылка требует HTTPS origin без пути')
            self.public_origin=public_origin.rstrip('/')
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='exchange-verify')
        self.tasks={}; self.task_lock=threading.Lock()

    def close(self): self.pool.shutdown(wait=True,cancel_futures=False)

    def submit_commit(self,actor,uid,*,selection=None):
        store=selection.store if selection is not None else self.store
        if getattr(store,'remote_commit',False):
            value=store.commit(actor,uid)
            return value,200 if value['state']=='committed' else 202
        key=(selection.id,selection.generation,uid) if selection is not None else ('builtin',None,uid)
        value=store.status(actor,uid)
        if value['state']=='committed': return value,200
        if value['state'] not in {'receiving','verifying','verified'} or value['offset']!=value['size']:
            fail('incomplete_file','Передача ещё не готова к проверке')
        with self.task_lock:
            for previous,task in list(self.tasks.items()):
                if task.done(): self.tasks.pop(previous,None)
            if key not in self.tasks:
                if len(self.tasks)>=8: fail('hardware_busy','Очередь проверок заполнена; повторите позже')
                with store._locked() as db:
                    db.execute("UPDATE uploads SET error_code=NULL,error_message=NULL WHERE id=? AND actor=? AND state IN ('receiving','verifying','verified')",(uid,actor)); db.commit()
                self.tasks[key]=self.pool.submit(self._commit,actor,uid,store)
        return value,202

    def _commit(self,actor,uid,store):
        try: store.commit(actor,uid)
        except Exception as exc:
            code=exc.code if isinstance(exc,ExchangeError) else 'commit_failed'
            message=str(exc) if isinstance(exc,ExchangeError) else 'Проверка прервалась. Исходник не изменён; прочитайте состояние передачи'
            with store._locked() as db:
                db.execute("UPDATE uploads SET error_code=?,error_message=? WHERE id=? AND actor=? AND state!='committed'",(code,message,uid,actor)); db.commit()


class Server(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True
    request_queue_size=16
    def __init__(self,address,app,tls_context=None):
        self.app,self.tls_context,self.slots=app,tls_context,threading.BoundedSemaphore(12)
        super().__init__(address,Handler)

    def process_request(self,request,address):
        if not self.slots.acquire(blocking=False):
            self.close_request(request); return
        try: super().process_request(request,address)
        except BaseException:
            self.slots.release(); raise

    def process_request_thread(self,request,address):
        try:
            request.settimeout(30)
            if self.tls_context:
                try: request=self.tls_context.wrap_socket(request,server_side=True)
                except (ssl.SSLError,OSError):
                    self.close_request(request); return
            super().process_request_thread(request,address)
        finally: self.slots.release()

    def handle_error(self,request,address): pass


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='NanoKVM-Exchange'
    sys_version=''
    def log_message(self,*args): pass
    def setup(self):
        super().setup(); self.connection.settimeout(30)
    @property
    def app(self): return self.server.app

    def handle_expect_100(self):
        try:
            self._host(); self._identity(write=True)
            if self._length()>MAX_CHUNK: fail('chunk_too_large','Порция превышает транспортный размер')
            self.send_response_only(100); self.end_headers(); return True
        except ExchangeError as exc:
            self._error(exc); return False

    def _headers(self,status,content_type,length,extra=None):
        self.response_started=True
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(length))
        if self.close_connection: self.send_header('Connection','close')
        self.send_header('Cache-Control','no-store, private')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for key,value in (extra or {}).items(): self.send_header(key,value)
        self.end_headers()

    def _json(self,status,data,extra=None):
        raw=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        self._headers(status,'application/json; charset=utf-8',len(raw),extra)
        if self.command!='HEAD': self.wfile.write(raw)

    def _error(self,exc):
        self.close_connection=True
        self._json(STATUS.get(exc.code,422),{'ok':False,'error':{'code':exc.code,'message':str(exc)}},
                   {'Retry-After':'1'} if exc.code=='preview_busy' else None)

    def _host(self):
        if len(self.headers.get_all('Host',[]))!=1: fail('origin_denied','Недопустимый адрес сервера')
        try: host=urlsplit('//'+self.headers['Host']).hostname
        except ValueError: fail('origin_denied','Недопустимый адрес сервера')
        if host not in self.app.allowed_hosts: fail('origin_denied','Недопустимый адрес сервера')

    def _origin(self):
        origin=self.headers.get('Origin')
        if (origin is not None and origin not in self.app.allowed_origins) or self.headers.get('Sec-Fetch-Site')=='cross-site':
            fail('origin_denied','Запрос с другого сайта отклонён')

    def _identity(self,write=False):
        auth=self.headers.get('Authorization')
        if auth is not None:
            if len(self.headers.get_all('Authorization',[]))!=1 or not auth.startswith('Bearer '): fail('unauthorized','Требуется вход')
            identity=self.app.auth.bearer(auth[7:])
        else:
            cookie=SimpleCookie()
            try: cookie.load(self.headers.get('Cookie',''))
            except Exception: fail('unauthorized','Требуется вход')
            token=cookie[COOKIE].value if COOKIE in cookie else ''
            identity=self.app.auth.session(token)
        if identity is None: fail('unauthorized','Требуется вход')
        if self.app.guard_id is not None and (identity['kind'] != 'token'
                or identity.get('token_id') != self.app.guard_id or identity['role'] != 'owner'):
            fail('forbidden','Требуется TID Guard')
        if write:
            self._origin()
            if identity['kind']=='session':
                import hmac
                if not hmac.compare_digest(self.headers.get('X-CSRF-Token',''),identity['csrf']): fail('csrf_failed','Обновите страницу и повторите действие')
        return identity

    def _length(self):
        if self.headers.get_all('Transfer-Encoding'): fail('invalid_framing','Нужен Content-Length; сетевые порции отправляются отдельно')
        values=self.headers.get_all('Content-Length',[])
        if len(values)!=1 or not re.fullmatch(r'[0-9]{1,18}',values[0]): fail('invalid_framing','Неверная длина запроса')
        return int(values[0])

    def _owner(self,who):
        if who.get('role')!='owner': fail('forbidden','Доступ устройства к папке не разрешает управление доступом или публичными ссылками')

    def _body(self):
        count=self._length()
        if count>MAX_JSON: fail('invalid_body','Слишком большой запрос управления')
        if self.headers.get_content_type()!='application/json': fail('invalid_body','Ожидался JSON')
        raw=self.rfile.read(count)
        if len(raw)!=count: fail('invalid_body','Запрос прерван')
        try: data=json.loads(raw.decode('utf8'))
        except (ValueError,RecursionError): fail('invalid_body','Неверный JSON')
        if not isinstance(data,dict): fail('invalid_body','Ожидался объект JSON')
        return data

    def _lcd_ref(self):
        ref=self.headers.get('X-Tid-Lcd-Ref','') if self.app.guard_id else ''
        return ref if re.fullmatch('[a-f0-9]{32}',ref) else ''

    def _lcd_user(self):
        from urllib.parse import unquote
        if self.app.guard_id:
            return unquote(self.headers.get('X-Tid-Lcd',''))[:48] or 'Storage'
        return 'Storage'

    def _download(self,*,token=None,oid=None,who=None,store=None):
        store=self.app.store if store is None else store
        if token is not None and not self.app.auth.clock_ok(): fail('clock_unhealthy','Время NanoKVM требует синхронизации')
        info=store.grant_info(token) if token is not None else store.object_info(oid)
        size,start,stop,partial=info['size'],0,info['size'],False
        etag='"'+info['sha']+'"'
        raw_range=self.headers.get('Range')
        if raw_range and self.headers.get('If-Range',etag)==etag:
            match=re.fullmatch(r'bytes=([0-9]*)-([0-9]*)',raw_range)
            if not match or not any(match.groups()) or size==0: fail('invalid_range','Недопустимый диапазон')
            if match[1]:
                start=int(match[1]); stop=min(size,int(match[2])+1) if match[2] else size
            else:
                count=int(match[2]); start=max(0,size-count)
                if count==0: fail('invalid_range','Недопустимый диапазон')
            if not 0<=start<stop<=size: fail('invalid_range','Диапазон вне файла')
            partial=True
        def authorized():
            if who is None: return self.app.auth.clock_ok()
            return bool(self.app.auth.bearer(who['credential']) if who['kind']=='token' else self.app.auth.session(who['credential']))
        stream=store.iter_download(token,object_id=oid,start=start,end=start if self.command=='HEAD' else stop,still_authorized=authorized,**({'head':self.command=='HEAD'} if token is not None else {}))
        try:
            # Validate identity/guard before promising response headers.
            first=next(stream,b'')
            extra={'Accept-Ranges':'bytes','ETag':etag,
                   'Content-Disposition':"attachment; filename=download; filename*=UTF-8''"+quote(info['name'],safe='')}
            if partial: extra['Content-Range']=f'bytes {start}-{stop-1}/{size}'
            self._headers(206 if partial else 200,'application/octet-stream',stop-start,extra)
            if self.command!='HEAD':
                self.app.devices.activity.pump(self,first,stream,getattr(self,'lcd_root','KVM')+'/'+str(info.get('path') or info['name']),
                                               stop-start,'Общая ссылка' if token is not None else self._lcd_user(),
                                               lcd_ref='' if token is not None else self._lcd_ref())
        finally: stream.close()

    def do_GET(self): self._dispatch()
    def do_HEAD(self): self._dispatch()
    def do_POST(self): self._dispatch()
    def do_PUT(self): self._dispatch()

    def _preview(self,oid,who,kind,*,selection=None):
        def authorized():
            return bool(self.app.auth.bearer(who['credential']) if who['kind']=='token'
                        else self.app.auth.session(who['credential']))
        if selection is None or selection.id=='builtin': previews=self.app.previews
        elif selection.id.startswith('host_'):
            from exchange_host_preview import HostPreviews
            previews=HostPreviews(selection.store)
        else: previews=SDPreviews(selection.store)
        with previews.open(oid,kind,authorized) as artifact:
            extra=dict(artifact.headers)
            extra['Content-Disposition']='inline; filename="preview.txt"' if kind=='text' else 'inline; filename="preview.jpg"'
            extra['Content-Security-Policy']="default-src 'none'; sandbox; frame-ancestors 'none'"
            extra['Cross-Origin-Resource-Policy']='same-origin'
            self._headers(200,artifact.content_type,artifact.length,extra)
            if self.command!='HEAD':
                for block in artifact.chunks(): self.wfile.write(block)

    def _dispatch(self):
        self.response_started=False
        try:
            self._host(); parsed=urlsplit(self.path); path=parsed.path
            if len(self.path)>2048: fail('invalid_path','Слишком длинный адрес')
            if self.command in {'GET','HEAD'} and re.fullmatch(r'/s/[A-Za-z0-9_-]{43}',path):
                self._download(token=path.rsplit('/',1)[1])
                if self.command=='GET':
                    with self.app.store._locked() as db:
                        self.app.store.file_event(db,'share_ok')
                        db.commit()
                return
            if self.app.guard_id is not None and (path=='/api/login' or not path.startswith('/api/')):
                fail('forbidden','Требуется TID Guard')
            if self.command in {'GET','HEAD'} and path in {'/','/app.js','/sha256.js','/style.css'}:
                name={'/':'index.html','/app.js':'app.js','/sha256.js':'sha256.js','/style.css':'style.css'}[path]
                raw=(ASSETS/name).read_bytes(); kind='text/html' if name.endswith('.html') else 'text/css' if name.endswith('.css') else 'text/javascript'
                self._headers(200,kind+'; charset=utf-8',len(raw))
                if self.command!='HEAD': self.wfile.write(raw)
                return
            if self.command=='POST' and path=='/api/login':
                self._origin(); body=self._body()
                token,csrf=self.app.auth.login(body.get('username'),body.get('password'),self.client_address[0])
                flags='; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800'+('; Secure' if self.app.cookie_secure else '')
                self._json(200,{'ok':True,'csrf':csrf},{'Set-Cookie':COOKIE+'='+token+flags}); return
            who=self._identity(write=self.command in {'POST','PUT'})
            if path in ('/api/guard/devices','/api/guard/client','/api/devices'):
                self._owner(who)
                if not self.app.guard_id or parsed.query or self.command!='POST':
                    fail('forbidden','Требуется TID Guard')
                data=self._body()
                if path=='/api/guard/devices':
                    action=data.get('action')
                    if action=='storage_info':
                        with self.app.devices.db() as db:
                            legacy=bool(db.execute("SELECT value FROM settings WHERE key='legacy'").fetchone()[0])
                            migrated=bool(db.execute("SELECT 1 FROM devices WHERE state='active' AND last_seen>0").fetchone())
                        result=dict(policy=self.app.store.file_policy(),legacy=legacy,migrated=migrated)
                    elif action=='storage_mode':
                        result=dict(policy=self.app.store.set_file_policy({'mode':data.get('mode'),'revision':data.get('revision')}))
                    elif action=='disable_legacy':
                        result=self.app.devices.owner(data,{})
                    else:
                        result={} if action in ('hosts','label_host') else self.app.devices.panel(data)
                        if action in ('hosts','label_host') or (action=='show' and result.get('device')):
                            from guard_devices import volume_key
                            hosts={}
                            labels={'builtin':'Встроенная память','sd':'SD-карта'}
                            for v in self.app.volumes.describe()['volumes']:
                                if v.get('kind')!='host' or not v.get('disk_label'):continue
                                h=hosts.setdefault(v['host_id'],dict(name=v.get('host_label') or 'ПК',disks=[]))
                                if v.get('computer'):h['name']=v['computer']
                                disk='Диск '+v['disk_label'].rstrip(':')
                                if v.get('available'):h['disks'].append(disk)
                                labels[volume_key(v)]=h['name']+' · '+disk
                            if action in ('hosts','label_host'):result=self.app.devices.hosts(hosts,data if action=='label_host' else None)
                            else:result['labels']=labels
                else:
                    client={}
                    if path=='/api/guard/client':
                        if not data.get('scope'):fail('forbidden','Нет доступа')
                        client=dict(guest=data['scope'],ceiling=data['ceiling'],valid=data['valid'])
                        data=data['request']
                    volumes={}
                    if data.get('action') in ('list','create','edit'):
                        for v in self.app.volumes.describe()['volumes']:
                            if v.get('available'):
                                from guard_devices import volume_key
                                volumes[volume_key(v)]=((v.get('computer') or v.get('host_label') or 'ПК')+' / '+v['disk_label']
                                    if v.get('disk_label') else v.get('namespace_path') or v.get('name') or v['id'])
                    if data.get('action')=='disable_legacy':fail('forbidden','Настройки доступны на экране KVM')
                    result=self.app.devices.owner(data,volumes,**client)
                self._json(200,dict(ok=True,**result)); return
            if path in ('/api/guard/audit','/api/s3/policy'):
                self._owner(who)
                if not self.app.guard_id or parsed.query:
                    fail('forbidden','Требуется TID Guard')
                if path=='/api/guard/audit' and self.command=='GET':
                    with self.app.store._locked() as db:
                        events=[tuple(r) for r in db.execute('SELECT id,stamp,kind FROM guard_file_events ORDER BY id')]
                    self._json(200,dict(ok=True,events=events)); return
                fail('forbidden','Недоступно')
            actor=who['actor']; body=None
            # Resolve once per request; never swap the application-global builtin store.
            # Authentication and S3 remain global; removable storage is owner-only.
            selection=self.app.volumes.resolve('builtin')
            query=parse_qs(parsed.query,keep_blank_values=True)
            if path.startswith('/api/volumes/'):
                match=re.fullmatch(r'/api/volumes/([a-z0-9_-]+)(/.*)',path)
                if not match: fail('volume_unknown','Накопитель не найден')
                volume_id,suffix=match.groups()
                if volume_id not in {'builtin','sd'} and not re.fullmatch(r'host_[a-f0-9]{32}_[a-z0-9_-]{1,32}',volume_id): fail('volume_unknown','Накопитель не найден')
                if not re.fullmatch(r'/(?:explorer|capacity|files(?:/[a-f0-9]{32}/(?:download|preview|rename|delete|restore|purge))?|trash|uploads(?:/[a-f0-9]{32}(?:/(?:commit|abort))?)?|owner/uploads(?:/[a-f0-9]{32}/abort)?|folders|entries/action)',suffix):
                    fail('unavailable','Маршрут недоступен для накопителя')
                if volume_id!='builtin': self._owner(who)
                headers=self.headers.get_all('X-Volume-Generation',[])
                generations=query.pop('volume_generation',[])
                if len(headers)>1 or len(generations)>1 or (headers and generations and headers[0]!=generations[0]):
                    fail('volume_changed','Поколение накопителя указано неоднозначно')
                generation=headers[0] if headers else generations[0] if generations else None
                if generation is not None and not re.fullmatch('[a-f0-9]{32}',generation):
                    fail('volume_changed','Подключение накопителя изменилось')
                # Even reads retain the selected card. No browser operation may silently
                # switch to a newly inserted card because its ID happens to be the same.
                if volume_id!='builtin' and generation is None:
                    fail('volume_changed','Выберите диск на экране накопителей')
                selection=self.app.volumes.resolve(volume_id,generation=generation,write=self.command in {'POST','PUT'})
                path='/api'+suffix
            store=selection.store
            self.lcd_root={'builtin':'KVM/Память','sd':'KVM/SD-карта'}.get(selection.id,'ПК')
            if self.command=='POST': body=self._body()
            if self.command in {'GET','HEAD'}:
                if path=='/api/volumes':
                    self._owner(who)
                    self._json(200,self.app.volumes.describe()); return
                if path in {'/api/preview-capabilities','/api/preview/capabilities'}:
                    self._json(200,dict(ok=True,**preview_capabilities())); return
                if path=='/api/s3/config':
                    self._owner(who)
                    policy=self.app.store.file_policy() if self.app.guard_id else None
                    self._json(200,dict(ok=True,policy=policy,**owner_config(self.app.s3_config_path))); return
                if path=='/api/windows/status':
                    self._owner(who)
                    self._json(200,dict(ok=True,**self.app.windows.status())); return
                if path=='/api/explorer':
                    result=store.explorer(query.get('path',[''])[0],deleted=query.get('trash',['0'])[0]=='1',offset=int(query.get('offset',['0'])[0]),search=query.get('search',[''])[0],sort=query.get('sort',['name'])[0],order=query.get('order',['asc'])[0])
                    self._json(200,dict(ok=True,**result)); return
                if path=='/api/session': self._json(200,{'ok':True,'csrf':who.get('csrf'),'kind':who['kind'],'role':who['role'],'configured':self.app.auth.configured()}); return
                if path=='/api/capacity': self._json(200,{'ok':True,'capacity':store.capacity(),'clock_ok':self.app.auth.clock_ok()}); return
                if path in {'/api/files','/api/trash'}:
                    offset=int(query.get('offset',['0'])[0])
                    self._json(200,{'ok':True,'files':store.list_files(deleted=path.endswith('trash'),offset=offset),'offset':offset}); return
                if path=='/api/uploads': self._json(200,{'ok':True,'uploads':[upload_result(u) for u in store.uploads(actor)]}); return
                if path=='/api/owner/uploads':
                    self._owner(who)
                    offset=int(query.get('offset',['0'])[0])
                    credentials={'token:'+t['id']:t for t in self.app.auth.tokens()}
                    uploads=[]
                    for item in store.owner_uploads(offset):
                        source=item.pop('actor'); credential=credentials.get(source,{})
                        item.update(own=source==actor,source_label=credential.get('label','Владелец в браузере' if source=='owner' else 'Устройство'),source_revoked=bool(credential.get('revoked')))
                        uploads.append(upload_result(item))
                    self._json(200,{'ok':True,'uploads':uploads,'offset':offset}); return
                if path=='/api/grants': self._owner(who); self._json(200,{'ok':True,'grants':store.grants(self.headers.get('X-Tid-Grant-Prefix',''))}); return
                if path=='/api/tokens': self._owner(who); self._json(200,{'ok':True,'tokens':self.app.auth.tokens()}); return
                match=re.fullmatch(r'/api/uploads/([a-f0-9]{32})',path)
                if match: self._json(200,{'ok':True,'upload':upload_result(store.status(actor,match[1]))}); return
                match=re.fullmatch(r'/api/files/([a-f0-9]{32})/download',path)
                if match: self._download(oid=match[1],who=who,store=store); return
                match=re.fullmatch(r'/api/files/([a-f0-9]{32})/preview',path)
                if match:
                    if set(query)!={'kind'} or len(query['kind'])!=1: fail('preview_unsupported','Укажите один вид предпросмотра')
                    self._origin()
                    self._preview(match[1],who,query['kind'][0],selection=selection); return
            if self.command=='PUT':
                match=re.fullmatch(r'/api/uploads/([a-f0-9]{32})',path)
                if not match: fail('unavailable','Маршрут недоступен')
                if set(query)!={'offset'} or len(query['offset'])!=1 or not re.fullmatch('[0-9]{1,18}',query['offset'][0]): fail('invalid_range','Неверное смещение')
                count=self._length()
                if count>MAX_CHUNK: fail('chunk_too_large','Слишком большая сетевая порция; отправитель должен разделить её автоматически')
                if self.headers.get_content_type()!='application/octet-stream': fail('invalid_body','Ожидались байты файла')
                value=store.append(actor,match[1],int(query['offset'][0]),self.rfile,count)
                self.app.devices.activity.update(match[1],self._lcd_user(),self.lcd_root+'/'+str(value.get('path') or value.get('name') or 'Файл'),
                                                 True,value.get('offset',0),value.get('size'),lcd_ref=self._lcd_ref())
                self._json(200,{'ok':True,'upload':upload_result(value)}); return
            if self.command=='POST':
                if path=='/api/windows/bundle':
                    self._owner(who)
                    raw=self.app.windows.bundle()
                    self._headers(200,'application/zip',len(raw),{'Content-Disposition':'attachment; filename="KVM-Windows.zip"'})
                    self.wfile.write(raw); return
                if path=='/api/s3/reveal':
                    self._owner(who)
                    result=owner_config(self.app.s3_config_path,reveal=True)
                    if not result.get('configured'): fail('unavailable','S3 ещё не настроен')
                    self._json(200,{'ok':True,'key_id':result['key_id'],'secret':result['secret']}); return
                if path=='/api/folders':
                    self._json(201,{'ok':True,'entry':store.mkdir(body.get('path'))}); return
                if path=='/api/entries/action':
                    result=store.tree_action(body.get('action'),body.get('entries'),request_id=body.get('request_id'),destination=body.get('destination',''),name=body.get('name'))
                    self._json(200,{'ok':True,'result':result}); return
                if path=='/api/logout':
                    if who['kind']=='session': self.app.auth.logout(who['credential'])
                    self._json(200,{'ok':True},{'Set-Cookie':COOKIE+'=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'+('; Secure' if self.app.cookie_secure else '')}); return
                if path=='/api/uploads':
                    if 'replace_id' in body:
                        if not self.app.guard_id or not isinstance(body['replace_id'],str) or not re.fullmatch('[a-f0-9]{32}',body['replace_id']):
                            fail('forbidden','Доступ запрещён')
                        value=store.begin_path(actor,body.get('request_id'),body.get('path'),body.get('size'),body.get('sha256'),replace_id=body['replace_id'])
                    elif body.get('path') is not None:
                        value=store.begin_path(actor,body.get('request_id'),body.get('path'),body.get('size'),body.get('sha256'))
                    else:
                        value=store.begin(actor,body.get('request_id'),body.get('name'),body.get('size'),body.get('sha256'))
                    self._json(201,{'ok':True,'upload':upload_result(value)}); return
                match=re.fullmatch(r'/api/uploads/([a-f0-9]{32})/(commit|abort)',path)
                if match:
                    if match[2]=='commit': value,code=self.app.submit_commit(actor,match[1],selection=selection)
                    else: value,code=store.abort(actor,match[1]),200
                    self.app.devices.activity.finish(match[1])
                    self._json(code,{'ok':True,'upload':upload_result(value)}); return
                match=re.fullmatch(r'/api/owner/uploads/([a-f0-9]{32})/abort',path)
                if match:
                    self._owner(who)
                    self._json(200,{'ok':True,'upload':upload_result(store.owner_abort(match[1]))}); return
                match=re.fullmatch(r'/api/files/([a-f0-9]{32})/(rename|delete|restore|purge)',path)
                if match:
                    value=store.manage(match[2],match[1],request_id=body.get('request_id'),new_name=body.get('name'))
                    self._json(200,{'ok':True,'result':value}); return
                if path=='/api/grants':
                    self._owner(who)
                    if not self.app.public_origin: fail('public_not_configured','Публичные ссылки ещё не настроены')
                    if not self.app.auth.clock_ok(): fail('clock_unhealthy','Синхронизируйте время NanoKVM')
                    grant=store.create_grant(body.get('file_id'),request_id=body.get('request_id'),expires_at=body.get('expires_at'),once=body.get('once',False))
                    grant['url']=self.app.public_origin+'/s/'+grant.pop('token')
                    self._json(201,{'ok':True,'grant':grant}); return
                if path=='/api/grants/revoke': self._owner(who); self._json(200,{'ok':True,'result':store.revoke_grant(body.get('request_id'))}); return
                if path=='/api/tokens/revoke':
                    if body.get('token_id')!=who.get('token_id'): self._owner(who)
                    self._json(200,{'ok':True,'result':self.app.auth.revoke_token(body.get('token_id'))}); return
            fail('unavailable','Маршрут недоступен')
        except ExchangeError as exc:
            if self.response_started:
                self.close_connection=True
                return
            try: self._error(exc)
            except (OSError,ConnectionError): pass
        except (BrokenPipeError,ConnectionResetError,socket.timeout): self.close_connection=True
        except Exception:
            self.close_connection=True
            if self.response_started: return
            try: self._json(500,{'ok':False,'error':{'code':'internal_error','message':'Операция прервалась. Перечитайте состояние; исходник не изменяется'}})
            except OSError: pass


def main():
    parser=argparse.ArgumentParser(description='NanoKVM exchange — local administration')
    parser.add_argument('--root',default='/var/lib/timenti-exchange')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('set-password').add_argument('--username',default='owner')
    token=sub.add_parser('create-token'); token.add_argument('--label',required=True); token.add_argument('--output',required=True); token.add_argument('--role',choices=['device','owner'],default='device')
    revoke=sub.add_parser('revoke-token'); revoke.add_argument('token_id')
    serve=sub.add_parser('serve'); serve.add_argument('--config',required=True)
    args=parser.parse_args()
    if args.command!='serve':
        auth=Auth(Path(args.root)/'metadata')
        if args.command=='set-password':
            password=getpass.getpass('Пароль обменника (не пароль Windows): ')
            if password!=getpass.getpass('Повторите пароль: '): raise SystemExit('Пароли не совпадают')
            auth.set_password(args.username,password); print('Пароль обменника сохранён локально; прежние веб-сеансы завершены.')
        elif args.command=='create-token': print(json.dumps(auth.provision_token(args.label,args.output,args.role),ensure_ascii=False))
        else: print(json.dumps(auth.revoke_token(args.token_id)))
        return
    cfg=json.loads(Path(args.config).read_text())
    # Read-only ACL access to one shared lock, never the privileged broker group.
    import exchange_usb_guard as coordination
    store=TreeExchange(args.root,reserve_bytes=cfg.get('reserve_bytes',2*1024**3),storage_guard=coordination.usb_activity,download_guard=coordination.usb_activity)
    auth=Auth(store.meta)
    host=cfg.get('listen','127.0.0.1'); context=None
    if cfg.get('tls_cert') and cfg.get('tls_key'):
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.minimum_version=ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cfg['tls_cert'],cfg['tls_key'])
    if not ipaddress.ip_address(host).is_loopback and context is None: raise SystemExit('Сетевой listener требует TLS; HTTP допускается только на loopback за локальным HTTPS proxy.')
    app=Application(store,auth,allowed_hosts=cfg.get('allowed_hosts',['127.0.0.1','localhost']),allowed_origins=cfg.get('allowed_origins',[]),public_origin=cfg.get('public_origin'),s3_config_path=cfg.get('s3_config_path'),guard_only=cfg.get('guard_only',False))
    server=Server((host,int(cfg.get('port',28445))),app,context)
    try: server.serve_forever()
    finally: server.server_close(); app.close()


if __name__=='__main__': main()
