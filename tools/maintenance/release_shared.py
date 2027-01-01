"""Common data-only delta. No site values are written to the common artifact.
The trust root and the exact code-only scope are local to the updater.
"""
import io,ipaddress,zipfile,hashlib,json,re
from pathlib import Path
from program_scope import DEFAULTS
KEYS=frozenset("""
guard/exchange/app.js guard/exchange/index.html guard/guard_auth.py guard/guest_policy.py guard/web/assets/guard.css
mcp/mcp-extra.py mcp/monitor_view.py mcp/nanokvm_control.py mcp/nanokvm_hid_reset.py mcp/nanokvm_transfer.py
mcp/rotate-transfers-v1.py mcp/windows_read.py panel/apps/Guard/editor.py panel/apps/Guard/hardware.py
panel/wifi_check.py panel/wifi_status.py portable/registration.py panel/screen.py panel/clockface.py panel/home25.py panel/preferences.py panel/home_loop.py portable/base-deps.json storage/exchange_usb_guard.py storage/web/app.js
storage/windows/Build-StorageApp.ps1 storage/windows/HostBridge.cs storage/windows/Install-PortableKVM.ps1
storage/windows/PortableKVM.Common.ps1 storage/windows/PortableKVM.Mount.ps1 storage/windows/Start-PortableKVM.ps1
storage/windows/StorageApp.cs storage/windows/Uninstall-PortableKVM.ps1
""".split())
ENGINE='manager/tid-release.pyz'
TRANSFER='mcp/nanokvm_transfer.py'
ORIGINS={
'storage/windows/StorageApp.cs':(b'AllowedOrigin = "https://',6),
'storage/windows/Start-PortableKVM.ps1':(b"'storage_origin' 'https://",2),
'storage/windows/Install-PortableKVM.ps1':(b"storage_origin = 'https://",1)}
SITE=b'storage.example.test'
LOCAL=b'@@TID_LEGACY_USB_IPV4@@'
KEY=b'TID-Guard / board programme delta / schema 1\0'
TAG=re.compile(r'v(?:0|[1-9]\d{0,3})(?:\.(?:0|[1-9]\d{0,3})){2}(?:-beta\.[1-9]\d{0,3})?',re.ASCII)
def version(tag):
    require(type(tag)==str and TAG.fullmatch(tag),'release tag')
    base,_,n=tag[1:].partition('-beta.')
    return (*map(int,base.split('.')),0 if n else 1,int(n or 0))

def is_beta(tag):return version(tag)[3]==0

def compatible_bases(build,extra):
    require(type(extra)==dict and len(extra)<=256,'compatibility list')
    for tag,h in extra.items():
        require(version(tag)<version(build) and type(h)==str and re.fullmatch('[a-f0-9]{64}',h),'compatibility entry')
    return extra

def require(a,why):
    if not a:raise ValueError(why)
def digest(b):return hashlib.sha256(b).hexdigest()
def encode(v):return json.dumps(v,sort_keys=True,separators=(',',':')).encode('ascii')

# First managed installation only. Pin the complete pre-0.9.0 set as a unit.
# No mixing files from two different releases to pass a preflight.
LEGACY='ee6239bd90b11d6adbd618ac15ba8ded5a3802dc0d688218c0ba2376c7813853'
# Some 0.9.3 installations were updated from 0.9.2 with the original
# 28-file installer. Pin their entire normalized 29-file baseline, not just
# a list of interchangeable LCD executables.
PANEL_UPGRADE_093='245efb1587bad0c84fc2a1c11d95c4d7c7099aa01078ace2cd135265878cfc34'
# The same managed 0.9.3 with the 0.9.2 launcher, now including all four
# newly tracked files. Accept only this full 33-file set on the 0.9.9 hop.
UPGRADED_093_33='96d825fed52df7a3a7e17bbc4d1f4f3ee87a5058cf8c799e2c69c76c9c964445'
def scope(keys):
    return KEYS <= set(keys) <= KEYS.union(DEFAULTS)

def validate_manifest(m,build=None):
    version(m['build'])
    schema=m['schema']
    require(type(schema)==int and schema in (1,2,3) and m['product']=='TID-Guard'
            and (build is None or m['build']==build),'release')
    fields={'product','schema','build','before','after'}
    if schema>=2:fields.add('compatible')
    if schema==3:fields.update(('introduced','engine'))
    require(set(m)==fields,'manifest fields')
    compatible_bases(m['build'],m.get('compatible',{}))
    for table in (m['after'],m['before']):
        require(type(table)==dict and all(type(s)==str and re.fullmatch('[a-f0-9]{64}',s)
                for s in table.values()),'source hashes')
    keys=set(m['after'])
    require(keys==set(m['before']) and (scope(keys) if schema==3 else keys==KEYS),'source scope')
    if schema==3:
        require(type(m['engine'])==str and re.fullmatch('[a-f0-9]{64}',m['engine']),'engine digest')
        new=m['introduced']
        require(type(new)==list and new==sorted(set(new)) and set(new)<=keys-KEYS
                and all(DEFAULTS[k]==m['before'][k] for k in new),'extension baseline')
    return keys

def layout(z,build):
    items=z.infolist()
    require(len(items)<=2+len(KEYS)+2*len(DEFAULTS) and
            all(0<x.file_size<=2*1024**2 for x in items) and
            sum(x.file_size for x in items)<=8*1024**2 and
            z.getinfo('manifest.json').file_size<=65536,'sizes')
    m=json.loads(z.read('manifest.json'))
    keys=validate_manifest(m,build)
    expected={'program/'+k for k in keys}|{'manifest.json'}|{'return/'+k for k in m.get('introduced',[])}
    if 'engine' in m:
        expected.add('support/updater.pyz')
        require('support/updater.pyz' in z.namelist() and digest(z.read('support/updater.pyz'))==m['engine'],'engine data')
    require(len(items)==len(expected) and set(z.namelist())==expected,'unexpected archive entries')
    for k in m.get('introduced',[]):
        require(digest(z.read('return/'+k))==m['before'][k],'return payload')
    return m

def check_baseline(build,actual,expected):
    require(set(actual)==set(expected) and scope(actual),'scope')
    if actual==expected:return
    if build=='v0.9.9' and digest(encode(actual))==UPGRADED_093_33:return
    if build=='v0.9.4' and digest(encode(actual))==PANEL_UPGRADE_093:return
    require(build=='v0.9.2' and set(actual)==KEYS and digest(encode(actual))==LEGACY,'unsupported installation')
def packed(rows):
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w') as z:
        for path,body in sorted(rows.items()):
            zi=zipfile.ZipInfo(path,(2026,1,1,0,0,0));zi.create_system=3;zi.external_attr=0o100600<<16
            # Reproducible across the release host and CI, independent of zlib.
            z.writestr(zi,body,compress_type=zipfile.ZIP_STORED)
    return out.getvalue()
def normalize(k,b):
    if k==TRANSFER:
        exp=rb'(?m)^USB_ADDRESS = "([0-9.]+)"\r?\nUSB_SUBNET = ipaddress\.ip_network\("([0-9./]+)"\)$'
        hits=list(re.finditer(exp,b))
        require(len(hits)==1,'unsupported USB deployment')
        m=hits[0];addr=ipaddress.IPv4Address(m[1].decode())
        net=ipaddress.IPv4Network(m[2].decode())
        require(net.prefixlen==24 and addr in net and addr not in (net.network_address,net.broadcast_address)
                and any(addr in ipaddress.ip_network(cidr) for cidr in ('10.0.0.0/8','192.168.0.0/16','172.16.0.0/12')),'USB profile')
        return b[:m.start()]+LOCAL+b[m.end():],m[0]
    if k in ORIGINS:
        anchor,expected=ORIGINS[k]
        seen=re.findall(re.escape(anchor)+rb'([a-z0-9.-]{3,253})["\x27]',b)
        require(len(seen)==1 and seen[0].count(b'.')>=1 and seen[0]!=SITE,'local storage profile')
        host=seen[0]
        require(all(re.fullmatch(rb'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',label) for label in host.split(b'.')) and b.count(host)==expected,'origin consistency')
        return b.replace(host,SITE),host
    return b,None
def compile_common(before,after,build):
    require(set(after)==KEYS,'scope')
    rows={}; old={};new={}
    for k in sorted(KEYS):
        lhs,v=normalize(k,before[k]);rhs,w=normalize(k,after[k])
        require(v==w,'deployment must not change')
        old[k]=digest(lhs);new[k]=digest(rhs)
        rows['program/'+k]=rhs
    rows['manifest.json']=encode(dict(product='TID-Guard',schema=1,build=build,before=old,after=new))
    return packed(rows)
def for_device(raw,build,inventory,read,*,return_from=None,restore=None):
    """For verified artifacts only. Also used offline by the release builder."""
    require(len(raw)<=4*1024*1024 and inventory['schema']==1 and not inventory['links'],'layout')
    data={};sites=set();actual={}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        m=layout(z,build)
        extra=m.get('compatible',{})
        restore=restore or {}
        require(not restore or (return_from and set(restore)==set(return_from.get('introduced',[]))
                and not (set(restore)&set(m['after']))),'return scope')
        result={**m['after'],**{k:digest(v) for k,v in restore.items()}}
        for k in sorted(result):
            orig=read(k); entry=inventory['files'][k]
            require(entry[:2]==[digest(orig),len(orig)] and entry[2] in (0o400,0o600,0o644,0o755) and entry[3:]==[0,0,1],'inventory drift '+k)
            old,local=normalize(k,orig)
            actual[k]=digest(old)
            new=restore[k] if k in restore else z.read('program/'+k)
            require(digest(new)==result[k],'payload')
            if k in ORIGINS:
                sites.add(local)
                require(new.count(SITE)==ORIGINS[k][1],'unresolved origin')
                new=new.replace(SITE,local)
            if k==TRANSFER:
                require(new.count(LOCAL)==1,'unresolved address')
                new=new.replace(LOCAL,local)
            require(LOCAL not in new and b'.example.test' not in new,'placeholder')
            if k.endswith('.py'):compile(new,k,'exec')
            data[k]=new
    if return_from is not None:
        # Only the exact stable base of the authenticated installed beta.
        require(is_beta(return_from['build']) and not is_beta(build)
                and version(build)<version(return_from['build'])
                and actual==return_from['after'] and result==return_from['before'],'incompatible return')
    elif digest(encode(actual)) not in extra.values():
        check_baseline(build,actual,m['before'])
    require(len(sites)==1,'inconsistent local origins')
    for n,h in json.loads(data['portable/base-deps.json']).items():
        name='panel/'+n
        require(name in inventory['files'] and (digest(data[name]) if name in data else inventory['files'][name][0])==h,'panel dependency')
    return data
def verified(raw,signature,pinned_public_key,build,inventory,read):
    # The verifying key belongs to the existing installation, never to the downloaded ZIP.
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    require(len(raw)<=4*1024*1024,'archive size')
    Ed25519PublicKey.from_public_bytes(pinned_public_key).verify(signature,KEY+raw)
    return for_device(raw,build,inventory,read)
def signed_manifest(raw,signature,pinned,tag=None):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    require(len(raw)<=4*1024*1024,'archive size')
    Ed25519PublicKey.from_public_bytes(pinned).verify(signature,KEY+raw)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return layout(z,tag)

def verified_return(target,source,pinned,build,current,inventory,read):
    previous=signed_manifest(*source,pinned,current)
    signed_manifest(*target,pinned,build)
    with zipfile.ZipFile(io.BytesIO(source[0])) as z:
        restore={k:z.read('return/'+k) for k in previous.get('introduced',[])}
    return for_device(target[0],build,inventory,read,return_from=previous,restore=restore)

def include_engine(data,raw,installed,inv):
    """Call only after verified(). Bind the extra target to the installed updater.
    Never import the incoming ZIP during verification. The running verifier,
    transaction, rollback and publisher key stay independent of this payload.
    """
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        m=layout(z,None)
        if 'engine' not in m:return data
        incoming=z.read('support/updater.pyz')
    row=inv['files'][ENGINE]
    require(row[:2]==[digest(installed),len(installed)] and row[3:]==[0,0,1] and
            row[2] in (0o400,0o600,0o644,0o755),'engine inventory')
    with zipfile.ZipFile(io.BytesIO(installed)) as a,zipfile.ZipFile(io.BytesIO(incoming)) as b:
        names=b.namelist()
        require(len(names)==len(set(names)) and len(names)<=32 and
                {'__main__.py','release_manager.py','inventory.py','transaction.py','release_public.py'}<=set(names)
                and all(re.fullmatch(r'[a-z_]+\.py',x) for x in names)
                and sum(info.file_size for info in b.infolist())<=1024**2,'engine modules')
        require(a.read('release_public.py')==b.read('release_public.py'),'publisher changed')
        for n in names:compile(b.read(n),n,'exec')
    if incoming==installed:return data
    return {**data,ENGINE:incoming}

def specialize(data,inventory,template,collector,tag):
    """Private transaction bound to this installation. Only trusted, local updater code is executable."""
    require(scope(set(data)-{ENGINE}) and template.count(b'PRODUCT_PLAN=None')==1,'updater template')
    plan=dict(schema=1,tag=tag,base=inventory,targets={k:digest(v) for k,v in data.items()})
    raw=encode(plan)
    transaction=template.replace(b'PRODUCT_PLAN=None',b'PRODUCT_PLAN='+repr(digest(raw)).encode())
    bundle={'__main__.py':b'from transaction import main\nmain()\n','inventory.py':collector,'transaction.py':transaction,'plan.json':raw}
    bundle.update({'payload/'+n:v for n,v in data.items()})
    return packed(bundle)
