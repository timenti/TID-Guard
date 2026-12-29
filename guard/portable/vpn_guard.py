"""Guard's authenticated WSS only. No new HTTP route, file API or credential read operation."""
import asyncio,json,re,socket,struct,os,stat
from pathlib import Path
SOCK=Path('/run/tid-portable/manager.sock')
HOLD=Path('/usr/local/lib/tid-portable/hold')
STATES={'probe','switch','direct','vpn','failed','unknown','lost'}
MODES={'off','auto','always'}
ERRORS={'invalid','empty','server','auth','busy','offline','locked','fetch','stale'}
IMPORT_REASONS=frozenset(('html','yaml','json','json_shape','encoding','no_records','oversize','chain',
                          'xhttp','profile','transport','security','unsafe','unsupported','invalid','socks',
                          'device_required','device_rejected','device_limit','device_local',
                          'placeholder','placeholder_device','no_tls','encryption'))
def public_result(result):
    if not isinstance(result,dict):return {'error':'offline'}
    extra={}
    issues=result.get('issues')
    if isinstance(issues,dict):
        extra['issues']={k:v for k,v in issues.items() if k in ('unsafe','invalid','unsupported','limit','socks') and type(v) is int and 1<=v<=2048}
    if result.get('error') in ERRORS:
        reason=result.get('reason')
        if result['error']=='empty' and type(reason) is str and reason in IMPORT_REASONS:extra['reason']=reason
        return dict(error=result['error'],**extra)
    types=result.get('types')
    if isinstance(types,list):
        extra['types']=sorted({x for x in types if type(x) is str and x in ('vless','vmess','trojan','socks','shadowsocks','hysteria2')})
    if (result.get('route') not in STATES or result.get('mode') not in MODES
        or type(result.get('count')) is not int or not 0<=result['count']<=64
        or not re.fullmatch('[a-f0-9]{32}',str(result.get('revision','')))):return {'error':'offline'}
    return dict({k:result[k] for k in ('count','route','mode','revision')},**extra)

async def contact(data):
    # The server lives in a service-owned directory, the parent /run is root-owned.
    folder=SOCK.parent.stat()
    if folder.st_mode&0o022 or SOCK.parent.resolve()!=SOCK.parent:raise ValueError()
    item=SOCK.lstat()
    if not stat.S_ISSOCK(item.st_mode) or item.st_uid!=folder.st_uid or folder.st_uid==os.geteuid():
        raise ValueError()
    read,write=await asyncio.open_unix_connection(str(SOCK),limit=2048)
    try:
        cred=write.get_extra_info('socket').getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12)
        if struct.unpack('3i',cred)[1]!=folder.st_uid:raise ValueError()
        write.write(json.dumps(data,separators=(',',':'),ensure_ascii=True).encode()+b'\n')
        await write.drain()
        return public_result(json.loads(await read.readline()))
    finally:
        write.close()

async def owner_request(ch,identifier,method,query,streaming,body,ProtocolError,AuthError,decode):
    ch.require_authorized()
    if (not ch.principal or ch.principal.role!='owner' or ch.visit_end is not None
        or getattr(ch,'files_only',False) or getattr(ch,'waiting_guest',None) is not None
        or method not in ('GET','POST') or query or streaming or identifier in ch.operations
        or len(body)>4096 or (method=='GET' and body)):raise ProtocolError('forbidden')
    if not await ch.gateway.authenticate(ch.gateway.auth.is_current,ch.principal):
        raise ProtocolError('forbidden')
    ch.require_authorized()
    try:HOLD.lstat()
    except FileNotFoundError:pass
    except OSError:raise ProtocolError('forbidden')
    else:
        if method!='GET':raise ProtocolError('forbidden')
        return await ch.local_response(identifier,{'standby':True,'mode':'off'})
    req={'action':'status'}
    data={}
    try:
        if method=='POST':
            try:data=decode(body)
            except (TypeError,ValueError,RecursionError):raise ProtocolError('invalid_body') from None
            if type(data) is not dict or any(type(v) is not str for v in data.values()):raise ProtocolError('invalid_body')
            action=data.get('action')
            allowed={'action','mode','code','revision'}|({'url'} if action=='import' else set())
            if action=='import' and data.get('plain_socks')=='confirm':allowed.add('plain_socks')
            if action=='import' and data.get('register_device')=='confirm':allowed.add('register_device')
            if (action not in ('import','mode','delete') or set(data)!=allowed or data['mode'] not in MODES
                or (action=='delete' and data['mode']!='off') or not re.fullmatch('[0-9]{6}',data['code'])
                or not re.fullmatch('[a-f0-9]{32}',data['revision']) or len(data.get('url',''))>2048):
                raise ProtocolError('invalid_body')
            try:
                auth=ch.gateway.auth
                await ch.gateway.authenticate(auth.consume_fresh_totp,ch.principal,data.pop('code'))
            except AuthError:
                return await ch.local_response(identifier,{'error':'auth'})
            ch.require_authorized()
            req=data
        try:reply=public_result(await asyncio.wait_for(contact(req),18 if method=='POST' else 2))
        except (OSError,ValueError,TypeError,asyncio.TimeoutError):
            reply={'error':'offline'}
        ch.require_authorized()
        if method=='POST' and 'error' not in reply:ch.gateway.lcd_event(ch,'settings')
        return await ch.local_response(identifier,reply)
    finally:
        if type(data) is dict:data.clear()
        req.clear()

