"""Accept data, never provider routing policies, executables, keys for the controller or DNS settings."""
import base64,http.client,ipaddress,json,os,re,socket,ssl,time,uuid
from urllib.parse import urlsplit,unquote,parse_qsl
MAX=524288
class Invalid(Exception):pass
class ProviderError(Invalid):
    """Only enum codes, never a provider's response text or header values."""
PROVIDER_CODES=('device_required','device_rejected','device_limit')
def require(cond):
    if not cond:raise Invalid()
def literal(ip):
    x=ipaddress.ip_address(ip)
    # IPv4 profile selected explicitly for this hardware. No mapped addresses, scopes or NAT64.
    require(x.version==4 and x.is_global and not x.is_reserved and not x.is_multicast and not x.is_loopback and not x.is_link_local)
    return str(x)
def hostname(host):
    require(isinstance(host,str) and 1<len(host)<=253 and host.isascii() and '.' in host)
    try:return literal(host)
    except ValueError:pass
    parts=host.lower().split('.')
    require(all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',p) for p in parts))
    require(re.fullmatch('[a-z]{2,63}',parts[-1]) and parts[-1] not in ('internal','local','localhost','lan','home','arpa','onion','invalid','test'))
    return host.lower()
def resolve(host):
    host=hostname(host)
    try:return literal(host)
    except ValueError:pass
    rows=socket.getaddrinfo(host+'.',443,socket.AF_INET,socket.SOCK_STREAM)
    require(rows)
    # Reject the entire answer set if any record is private. Do not look up the hostname twice.
    return [literal(row[4][0]) for row in rows][0]
def source(raw):
    require(type(raw) is str and 10<len(raw)<=2048 and raw.isascii() and not re.search(r'[\x00-\x20\x7f\\#]',raw))
    p=urlsplit(raw)
    require(p.scheme=='https' and p.hostname and p.username is None and p.password is None and p.port in (None,443))
    host=hostname(p.hostname)
    require(p.netloc.lower() in (host,host+':443'))
    return host,(p.path or '/')+('?'+p.query if p.query else '')
def provider_check(res,sent):
    def enabled(name):
        return str(res.getheader(name,'')).strip().lower() in ('true','1')
    if enabled('x-hwid-max-devices-reached') or enabled('x-hwid-limit'):
        raise ProviderError('device_limit')
    if enabled('x-hwid-not-supported'):
        raise ProviderError('device_rejected' if sent else 'device_required')
def fetch(raw,*,device=None):
    host,target=source(raw)
    extra=''
    if device is not None:
        require(type(device) is str and re.fullmatch('[a-f0-9]{32}',device))
        extra='X-HWID: '+device+'\r\nX-Device-OS: Linux\r\nX-Device-Model: NanoKVM Pro\r\n'
    address=resolve(host)
    ctx=ssl.create_default_context()
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    end=time.monotonic()+7
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as conn:
        conn.settimeout(4)
        conn.connect((address,443))
        with ctx.wrap_socket(conn,server_hostname=host) as stream:
            stream.sendall(('GET '+target+' HTTP/1.1\r\nHost: '+host+'\r\n'+extra+'User-Agent: TID-Guard/26.5b (sing-box/1.14.11)\r\nAccept: text/plain, application/json;q=0.9\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n').encode('ascii'))
            with http.client.HTTPResponse(stream) as res:
                res.begin()
                provider_check(res,device is not None)
                require(res.status==200 and res.getheader('Content-Encoding','identity').lower()=='identity')
                require(res.length is None or 0<res.length<=MAX)
                data=bytearray()
                while len(data)<=MAX:
                    remaining=end-time.monotonic()
                    require(remaining>0)
                    stream.settimeout(min(remaining,3.))
                    block=res.read1(min(32768,MAX+1-len(data)))
                    if not block:break
                    data.extend(block)
                require(0<len(data)<=MAX and not res.length)
                return bytes(data)
def b64(s):
    v=''.join(s.split())
    return base64.b64decode(v+'='*(-len(v)%4),altchars=b'-_',validate=True)
def clean(v,n=253):
    require(type(v) is str and 0<len(v)<=n and all(c.isprintable() for c in v))
    return v
def pairs(items):
    result={}
    for k,v in items:
        require(k not in result)
        result[k]=v
    return result
def from_json(obj):
    # Only a single selected VLESS/Trojan outbound is converted. Never run the supplied Xray document.
    entries=[o for o in obj['outbounds'] if o.get('protocol') in ('vless','trojan')]
    require(len(entries)==1)
    o=entries[0];proto=o['protocol'];st=o['streamSettings']
    from formats import secure,number,Unsupported
    require(not o.get('proxySettings') and not st.get('sockopt',{}).get('dialerProxy'))
    if proto=='vless':
        node,=o['settings']['vnext'];u,=node['users'];secret=u['id']
        if u.get('encryption','none') not in ('','none'):raise Unsupported('encryption')
    else:
        node,=o['settings']['servers'];secret=node['password'];u={}
    kind=st['security'];net=st.get('network','tcp')
    t=st.get(kind+'Settings',{})
    secure(t)
    if kind=='reality' and t.get('publicKey') and t.get('password'):
        require(t['publicKey']==t['password'])
    require(not t.get('allowInsecure') and not t.get('insecure'))
    q={'security':kind,'type':net,'flow':u.get('flow',''),'sni':t.get('serverName') or node['address'],
       'pbk':t.get('publicKey') or t.get('password',''),'sid':t.get('shortId',''),'fp':t.get('fingerprint','')}
    if net in ('ws','httpupgrade'):
        ws=st[net+'Settings'];q.update(path=ws.get('path','/'),host=ws.get('host') or ws.get('headers',{}).get('Host',''))
    if net=='grpc':q['serviceName']=st['grpcSettings']['serviceName']
    if t.get('alpn'):q['alpn']=t['alpn']
    return proto,node['address'],number(node['port']),secret,q
def from_uri(s):
    require(isinstance(s,str) and len(s)<=8192 and not re.search(r'[\x00-\x1f\\]',s))
    p=urlsplit(s)
    require(p.scheme in ('vless','trojan') and p.username and p.password is None and p.path in ('','/'))
    q=pairs(parse_qsl(p.query,keep_blank_values=True,errors='strict',max_num_fields=48))
    return p.scheme,p.hostname,p.port,unquote(p.username,errors='strict'),q
def outbound(entry):
    from formats import extra,secure,tls_opts,Unsupported
    node=extra(entry)
    if node is not None:return node
    proto,server,port,secret,q=from_uri(entry) if isinstance(entry,str) else from_json(entry)
    secure(q)
    if q.get('type') in ('xhttp','splithttp'):raise Unsupported('xhttp')
    for k in ('fp','security','type','headerType','encryption'):
        if isinstance(q.get(k),str):q[k]=q[k].lower()
    if q.get('encryption','none')=='' and q.get('security') in ('tls','reality'):
        q['encryption']='none'
    if q.get('encryption','none')!='none':raise Unsupported('encryption')
    if q.get('security') in ('none','') or (proto=='vless' and 'security' not in q):
        if port==1 or server in ('127.0.0.1','0.0.0.0','::1','localhost'):raise Unsupported('placeholder')
        raise Unsupported('no_tls')
    require(type(port) is int and 1<=port<=65535)
    host=hostname(server)
    mode=q.get('security','tls' if proto=='trojan' else '')
    require(mode in ('tls','reality') and q.get('encryption','none')=='none' and q.get('headerType','none')=='none')
    for key in q:
        if key.lower() in ('allowinsecure','insecure','skip-cert-verify'):require(q[key] in ('0','false',''))
    tls={'enabled':True,'server_name':hostname(q.get('sni') or host)}
    out={'type':proto,'server':host,'server_port':port,'tls':tls_opts(q,tls)}
    if proto=='vless':
        out['uuid']=str(uuid.UUID(clean(secret,40)))
        require(q.get('flow','') in ('','xtls-rprx-vision'))
        if q.get('flow'):out['flow']=q['flow']
    else:out['password']=clean(secret,512)
    fp=q.get('fp','') or ('chrome' if mode=='reality' else '')
    if fp:
        require(fp in ('chrome','firefox','safari','ios','edge','android','random','randomized'))
        tls['utls']={'enabled':True,'fingerprint':fp}
    if mode=='reality':
        require(proto=='vless' and re.fullmatch('[a-zA-Z0-9_-]{43}=?',q['pbk']) and len(b64(q['pbk']))==32)
        q['pbk']=q['pbk'].rstrip('=')
        sid=q.get('sid','')
        require(re.fullmatch('(?:[a-fA-F0-9]{2}){0,8}',sid))
        tls['reality']={'enabled':True,'public_key':q['pbk'],'short_id':sid}
    net=q.get('type','tcp')
    require(not out.get('flow') or net in ('tcp','raw'))
    if net in ('ws','httpupgrade'):
        path=clean(q.get('path','/'),1024)
        require(path.startswith('/') and ' ' not in path)
        name=hostname(q.get('host') or tls['server_name'])
        out['transport']=dict(type=net,path=path,**({'host':name} if net=='httpupgrade' else {'headers':{'Host':name}}))
    elif net=='grpc':out['transport']={'type':'grpc','service_name':clean(q['serviceName'])}
    elif net not in ('tcp','raw'):raise Unsupported('transport')
    return out
class DocumentError(Invalid):
    """Fixed categories only. No provider text in diagnostic results."""

def decode_document(body):
    require(type(body) is bytes and 0<len(body)<=MAX)
    s=body.decode('utf-8-sig').strip()
    for level in range(3):
        if not s:raise DocumentError('no_records')
        # A page may contain example URLs. Never scrape them.
        if s.startswith('<') or re.search(r'(?im)^[ \t]*<(?:!doctype[ \t]+html|html\b|head\b|body\b)',s):
            raise DocumentError('html')
        if s.startswith(('#','//')):
            s=re.sub(r'\A(?:(?:#|//)[^\n]*\n[ \t\r\n]*)+','',s)
        if re.search(r'(?m)^(?:proxies|proxy-groups|proxy-providers)\s*:',s):
            raise DocumentError('yaml')
        if s.startswith(('[','{','"')):
            try:obj=json.loads(s,object_pairs_hook=pairs)
            except (ValueError,Invalid,RecursionError):raise DocumentError('json') from None
            if isinstance(obj,str):
                s=obj.strip()
                continue
            if isinstance(obj,dict):
                for key in ('links','configs','servers','data'):
                    if set(obj)=={key} and isinstance(obj[key],list):
                        obj=obj[key]
                        break
                if isinstance(obj,dict) and not ('outbounds' in obj or 'protocol' in obj or 'add' in obj or 'type' in obj):
                    raise DocumentError('json_shape')
            return obj if isinstance(obj,list) else [obj]
        # Metadata, including a URL in a comment, is not a server.
        lines=[l.strip() for l in s.splitlines() if l.strip() and not l.lstrip().startswith(('#','//'))]
        if not lines:raise DocumentError('no_records')
        if any('://' in line for line in lines):return lines
        try:s=b64(''.join(lines)).decode('utf-8-sig').strip()
        except (ValueError,UnicodeError):raise DocumentError('encoding') from None
    raise DocumentError('encoding')

def entries(rows):
    """Unpack independent servers only. Never apply remote routing or chained proxies."""
    for row in rows:
        if isinstance(row,str) and row.lstrip().startswith('{'):
            try:row=json.loads(row,object_pairs_hook=pairs)
            except (Invalid,ValueError,RecursionError):yield None;continue
        if isinstance(row,dict) and 'protocol' in row and 'settings' in row and 'outbounds' not in row:
            row={'outbounds':[row],'remarks':row.get('remarks') or row.get('remark') or row.get('name') or ''}
        if not isinstance(row,dict) or 'outbounds' not in row:
            yield row
            continue
        outs=row['outbounds']
        if type(outs) is not list or not outs or not all(type(o) is dict for o in outs):
            yield None
            continue
        if len(outs)>2048:raise DocumentError('oversize')
        if any(o.get('proxySettings') or o.get('detour') or
               (isinstance(o.get('dialer'),dict) and o['dialer'].get('detour')) or
               (isinstance(o.get('streamSettings'),dict) and
                isinstance(o['streamSettings'].get('sockopt'),dict) and o['streamSettings']['sockopt'].get('dialerProxy'))
               for o in outs):
            raise DocumentError('chain')
        for o in outs:
            if o.get('protocol') in ('blackhole','freedom','dns') or ('protocol' not in o and o.get('type') in ('selector','urltest','block','direct','dns')):
                continue
            if 'protocol' not in o and 'type' in o:
                yield o
            else:
                yield {'outbounds':[o],'remarks':row.get('remarks') or row.get('remark') or row.get('name') or o.get('remarks') or o.get('tag','')}

def inventory(body,allow_socks=False,*,locations=None,diagnosis=None,titles=None):
    from formats import Unsupported,Unsafe
    rows=decode_document(body)
    if len(rows)>2048:raise DocumentError('oversize')
    result=[]
    report=dict(unsupported=0,unsafe=0,invalid=0,limit=0,socks=0)
    for index,row in enumerate(entries(rows)):
        if index>=2048:raise DocumentError('oversize')
        if isinstance(row,str) and (not row.strip() or row.lstrip().startswith(('#','//'))):continue
        try:item=outbound(row.strip() if type(row) is str else row)
        except Unsupported as exc:
            report['unsupported']+=1
            if diagnosis is not None and exc.args in (('xhttp',),('security',),('transport',),('profile',),
                                                     ('no_tls',),('encryption',),('placeholder',)):
                diagnosis.add(exc.args[0])
            continue
        except Unsafe:report['unsafe']+=1;continue
        except (Invalid,TypeError,AttributeError,KeyError,ValueError,IndexError,OverflowError):report['invalid']+=1;continue
        if item['type']=='socks' and 'password' in item and allow_socks is not True:
            report['socks']+=1
            continue
        if item in result:continue
        if len(result)>=64:report['limit']+=1;continue
        if titles is not None:
            from catalogue import title
            titles.append(title(row,item))
        if locations is not None:
            from catalogue import location
            label={'remarks':row.get('tag')} if type(row) is dict and 'type' in row and 'server' in row else row
            locations.append(location(label))
        result.append(item)
    return result,{k:v for k,v in report.items() if v}
def parse(body):
    result,_=inventory(body)
    require(result)
    return result

