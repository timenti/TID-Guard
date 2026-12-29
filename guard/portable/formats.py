"""Data adapters for the formats documented by Happ. Never execute provider JSON."""
import re,json,uuid
from urllib.parse import unquote,urlsplit,parse_qsl
from subscriptions import Invalid,require,b64,clean,pairs,hostname
CIPHERS={'aes-128-gcm','aes-192-gcm','aes-256-gcm','chacha20-ietf-poly1305','xchacha20-ietf-poly1305',
         '2022-blake3-aes-128-gcm','2022-blake3-aes-256-gcm','2022-blake3-chacha20-poly1305'}
class Unsupported(Invalid):pass
class Unsafe(Invalid):pass

def number(n,maxv=65535):
    require(re.fullmatch('[0-9]{1,5}',str(n)) and 0<int(n)<=maxv)
    return int(n)
def obj64(s):return b64(s).decode('utf-8-sig')
def endpoint(proto,server,port):
    return {'type':proto,'server':hostname(server),'server_port':number(port)}
def query(q):
    items=pairs(parse_qsl(q,keep_blank_values=True,errors='strict',max_num_fields=48))
    secure(items)
    return items
def secure(q):
    for k,v in q.items():
        name=k.lower()
        if name in ('insecure','allowinsecure','allow_insecure','skip-cert-verify','skip_cert_verify') and v not in (False,0,'0','false','',None):
            raise Unsafe()
        if name in ('pinsha256','pinnedpeercertificatechainsha256','pinsha256cert','cert','certificate','ech','echconfig','echconfiglist','ca','pin','peerkey','pqv','pinnedpeercertificatepublickeysha256') and v:raise Unsupported()
        if name in ('plugin','plugin_opts','plugin-opts','detour','proxysettings','dialerproxy','proxy') and v:raise Unsupported()
def tls_opts(q,t):
    secure(q)
    if q.get('alpn'):
        names=q['alpn'] if isinstance(q['alpn'],list) else q['alpn'].split(',')
        require(1<=len(names)<=6 and all(re.fullmatch('[a-zA-Z0-9./-]{1,24}',v) for v in names))
        t['alpn']=names
    return t
def raw_auth(link):
    # SIP002, legacy whole-base64 SS and both forms of user:pass SOCKS5.
    scheme,raw=link.split('://',1)
    raw=raw.split('#',1)[0]
    raw,_,args=raw.partition('?')
    q=query(args)
    if '@' not in raw and not re.search(r':\d+/?$',raw):
        raw=obj64(unquote(raw,errors='strict'))
    info,sep,addr=raw.rpartition('@')
    ep=urlsplit('tcp://'+addr)
    require(ep.path in ('','/') and not ep.query and not ep.fragment and all(c.isprintable() for c in raw))
    require(q.get('security','none') in ('','none') and not q.get('tls'))
    if sep:
        info=unquote(info,errors='strict')
        if ':' not in info:info=obj64(info)
        require(':' in info)
        user,password=info.split(':',1)
    else:user=password=None
    return auth_node(scheme.lower(),ep.hostname,ep.port,user,password)
def auth_node(proto,server,port,user,password):
    if proto in ('ss','shadowsocks'):
        node=endpoint('shadowsocks',server,port)
        if user not in CIPHERS:raise Unsupported()
        password=clean(password,1024)
        if user.startswith('2022-'):
            size=16 if '128' in user else 32
            keys=password.split(':')
            require(len(keys)<=4 and all(len(b64(k))==size for k in keys))
        node.update(method=user,password=password)
    else:
        require(proto in ('socks','socks5'))
        node=endpoint('socks',server,port)
        node['version']='5'
        if user is not None or password is not None:
            clean(user);clean(password)
            require(len(user.encode())<=255 and len(password.encode())<=255)
            node.update(username=user,password=password)
    return node

def hysteria(server,ports,password,q):
    secure(q)
    require(q.get('security','tls')=='tls')
    ports=str(q.get('mport') or q.get('port') or ports).split(',')
    require(1<=len(ports)<=32)
    ranges=[]
    for part in ports:
        one,_,two=part.partition('-')
        start=number(one);end=number(two or one)
        require(start<=end and (not _ or two))
        ranges.append((start,end))
    node=endpoint('hysteria2',server,ranges[0][0])
    if len(ranges)>1 or ranges[0][0]!=ranges[0][1]:
        node.pop('server_port')
        node['server_ports']=[f'{l}:{r}' for l,r in ranges]
        hop=number(q.get('mportHopInt') or q.get('hop-interval','30'),3600)
        require(hop>=5)
        node['hop_interval']=str(hop)+'s'
    node['password']=clean(password,1024)
    node['tls']=tls_opts(q,dict(enabled=True,server_name=hostname(q.get('sni') or q.get('peer') or server)))
    if q.get('obfs'):
        require(q['obfs']=='salamander')
        node['obfs']={'type':'salamander','password':clean(q.get('obfs-password') or q.get('obfsPassword'),512)}
    return node
def hy_uri(link):
    u=urlsplit(link)
    q=query(u.query)
    require(u.path in ('','/'))
    auth,_,dest=u.netloc.rpartition('@')
    server,_,ports=dest.rpartition(':')
    require(server and ports and '@' not in auth and not (auth and q.get('auth')))
    return hysteria(server,ports,unquote(auth,errors='strict') or q.get('auth'),q)
def vmess(entry):
    secure(entry)
    require(str(entry.get('aid') or '0')=='0')
    node=endpoint('vmess',entry['add'],entry['port'])
    cipher=entry.get('scy') or 'auto'
    if cipher not in ('auto','aes-128-gcm','chacha20-poly1305'):raise Unsafe()
    node.update(uuid=str(uuid.UUID(clean(entry['id'],40))),security=cipher,alter_id=0)
    sec=entry.get('tls','')
    net=entry.get('net') or 'tcp'
    if sec=='tls':
        tls=tls_opts(entry,dict(enabled=True,server_name=hostname(entry.get('sni') or entry.get('host') or entry['add'])))
        if entry.get('fp'):
            require(entry['fp'] in ('chrome','firefox','safari','ios','edge','android','random','randomized'))
            tls['utls']=dict(enabled=True,fingerprint=entry['fp'])
        node['tls']=tls
    else:require(sec in ('','none') and not entry.get('alpn'))
    if net in ('tcp','raw'):require(entry.get('type') in (None,'','none'))
    elif net in ('ws','httpupgrade'):
        path=clean(entry.get('path') or '/',1024)
        require(path.startswith('/') and ' ' not in path)
        host=hostname(entry.get('host') or entry.get('sni') or entry['add'])
        node['transport']=dict(type=net,path=path,**({'host':host} if net=='httpupgrade' else {'headers':{'Host':host}}))
    elif net=='grpc':node['transport']=dict(type='grpc',service_name=clean(entry['path']))
    else:raise Unsupported()
    return node
def native_json(o):
    """Convert a small, explicit sing-box subset to the common checked input."""
    def fields(obj,allowed):
        require(type(obj) is dict)
        secure(obj)
        if set(obj)-set(allowed.split()):raise Unsupported('profile')
    kind=o['type']
    if kind not in ('vless','trojan','vmess','shadowsocks','socks','hysteria2'):raise Unsupported('profile')
    specific={'vless':'uuid flow tls transport','trojan':'password tls transport',
              'vmess':'uuid security alter_id tls transport','shadowsocks':'method password',
              'socks':'username password version','hysteria2':'password tls obfs'}
    fields(o,'type tag server server_port network '+specific[kind])
    require(o.get('network','')=='')
    addr,port=o['server'],number(o['server_port'])
    if kind=='shadowsocks':return auth_node(kind,addr,port,o['method'],o['password'])
    if kind=='socks':
        require(str(o.get('version','5'))=='5')
        return auth_node(kind,addr,port,o.get('username'),o.get('password'))
    tls=o['tls']
    fields(tls,'enabled server_name insecure alpn utls reality')
    if tls.get('enabled') is not True:raise Unsafe()
    u=tls.get('utls',{})
    fields(u,'enabled fingerprint')
    fp=u.get('fingerprint','') if u.get('enabled') is True else ''
    r=tls.get('reality',{})
    fields(r,'enabled public_key short_id')
    reality=r.get('enabled') is True
    if r and not reality:raise Unsupported('profile')
    if reality and kind!='vless':raise Unsupported('security')
    sni=tls.get('server_name') or addr
    opt={'serverName':sni,'fingerprint':fp,'alpn':tls.get('alpn')}
    if reality:opt.update(publicKey=r['public_key'],shortId=r.get('short_id',''))
    tr=o.get('transport',{})
    require(type(tr) is dict)
    net=tr.get('type','tcp')
    sec='reality' if reality else 'tls'
    stream={'network':net,'security':sec,sec+'Settings':opt}
    if net in ('ws','httpupgrade'):
        fields(tr,'type path headers host')
        headers=tr.get('headers',{})
        fields(headers,'Host host')
        names=[x for x in (tr.get('host'),headers.get('Host'),headers.get('host')) if x]
        require(len(names)<=1)
        stream[net+'Settings']={'path':tr.get('path','/'),'host':names[0] if names else ''}
    elif net=='grpc':
        fields(tr,'type service_name')
        stream['grpcSettings']={'serviceName':tr['service_name']}
    elif net in ('xhttp','splithttp'):raise Unsupported('xhttp')
    elif tr:raise Unsupported('transport')
    if kind=='hysteria2':
        if u:raise Unsupported('profile')
        q={'sni':sni,'alpn':tls.get('alpn')}
        if 'obfs' in o:
            fields(o['obfs'],'type password')
            q.update(obfs=o['obfs']['type'],obfsPassword=o['obfs']['password'])
        return hysteria(addr,port,o['password'],q)
    server={'address':addr,'port':port}
    if kind=='trojan':
        server['password']=o['password']
        settings={'servers':[server]}
    else:
        user={'id':o['uuid']}
        if kind=='vless':user['flow']=o.get('flow','')
        else:user.update(alterId=o.get('alter_id',0),security=o.get('security','auto'))
        server['users']=[user]
        settings={'vnext':[server]}
    from subscriptions import outbound
    return outbound({'outbounds':[{'protocol':kind,'settings':settings,'streamSettings':stream}]})

def extra_json(entry):
    require(type(entry) is dict)
    if 'type' in entry and 'server' in entry and 'outbounds' not in entry:return native_json(entry)
    if 'add' in entry and 'id' in entry:return vmess(entry)
    items=[o for o in entry['outbounds'] if o.get('protocol') not in ('freedom','blackhole','dns')]
    if len(items)!=1:raise Unsupported()
    o=items[0]
    stream=o.get('streamSettings',{})
    secure(o);secure(stream);secure(stream.get('sockopt',{}))
    if stream.get('network') in ('xhttp','splithttp'):raise Unsupported('xhttp')
    tls=stream.get('tlsSettings',{})
    secure(tls)
    proto=o['protocol']
    if proto in ('vless','trojan'):return None
    if proto=='vmess':
        server,=o['settings']['vnext']
        user,=server['users']
        net=stream.get('network','tcp')
        extra=stream.get(net+'Settings',{})
        return vmess({'add':server['address'],'port':server['port'],'id':user['id'],'aid':user.get('alterId'),
            'scy':user.get('security','auto'),'net':net,'host':extra.get('host') or extra.get('headers',{}).get('Host'),
            'path':extra.get('path') or extra.get('serviceName'),'tls':stream.get('security',''),
            'sni':tls.get('serverName'),'fp':tls.get('fingerprint'),'alpn':tls.get('alpn')})
    server,=o['settings']['servers']
    secure(server)
    if proto in ('hysteria2','hy2'):
        q=dict(tls,sni=tls.get('serverName'))
        return hysteria(server['address'],server['port'],server.get('password') or server.get('auth'),q)
    require(stream.get('network','tcp') in ('tcp','raw') and stream.get('security','none') in ('none',''))
    if proto=='shadowsocks':
        return auth_node(proto,server['address'],server['port'],server['method'],server['password'])
    if proto in ('socks','socks5'):
        require(str(server.get('version','5'))=='5')
        user,=server.get('users') or [{}]
        return auth_node(proto,server['address'],server['port'],user.get('user'),user.get('pass'))
    raise Unsupported()
def extra(entry):
    if not isinstance(entry,str):return extra_json(entry)
    require(0<len(entry)<=8192 and not re.search(r'[\x00-\x1f\\]',entry))
    proto,sep,rest=entry.partition('://')
    if not sep:raise Invalid()
    if proto.lower() in ('ss','socks','socks5'):return raw_auth(entry)
    if proto.lower() in ('hy2','hysteria2'):return hy_uri(entry)
    if proto.lower()=='vmess':
        return vmess(json.loads(obj64(rest.split('#',1)[0]),object_pairs_hook=pairs))
    if proto.lower() not in ('vless','trojan'):raise Unsupported()
    return None

