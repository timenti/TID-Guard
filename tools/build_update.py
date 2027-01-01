"""Reproduce the exact release bytes locally and in CI. CI gets no signing key."""
from pathlib import Path
import argparse,sys,json,re
ROOT=Path(__file__).resolve().parents[1]
HERE=ROOT/'tools/maintenance'
sys.path[:0]=[str(HERE),str(ROOT)]
from tools import bundle,check_release_catalogue
import release_shared as r
from release_public import PUBLIC
from release_client import version
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

def path(k):
    group,rel=k.split('/',1)
    group={'panel':'guard/panel','mcp':'server','portable':'guard/lib'}.get(group,group)
    return group+'/'+('mcp_extra.py' if rel=='mcp-extra.py' else rel)

def panel_tag():
    panel=ROOT/'guard/portable/ui/preferences.py'
    tag,=re.findall(r"^RELEASE='([^']+)'$",panel.read_text('utf8'),re.M)
    version(tag)
    return tag

def compat(tag):
    path=HERE/'release_compatible.json'
    info=json.loads(path.read_bytes())
    r.require(info['target']==tag,'compatibility target')
    return r.compatible_bases(tag,info['sources'])

def unmanaged(board,windows,tag):
    """Report public suite files that the board transaction does not own."""
    managed={path(k) for k in r.KEYS.union(r.DEFAULTS)}
    r.require(managed<=board.keys(),'managed program disappeared')
    files={k:v for k,v in board.items() if k not in managed}
    # The fresh installer renders its own User APP manifest from the tag.
    # No other manifest fields may drift unnoticed.
    label=b'version = "'+tag.removeprefix('v').encode()+b'"'
    name='guard/panel/app.toml'
    r.require(files[name].count(label)==1,'User APP version')
    files[name]=files[name].replace(label,b'version = "<release>"')
    files.update({'windows-client/'+n:v for n,v in windows.items()})
    return {k:r.digest(v) for k,v in files.items()}

def check_coverage(board,windows,tag):
    # This file is a review gate, never a list of writable device paths.
    approved=json.loads((HERE/'unmanaged_base.json').read_bytes())
    current=unmanaged(board,windows,tag)
    drift=sorted(k for k in approved.keys()|current.keys() if approved.get(k)!=current.get(k))
    r.require(not drift,'outside the board update, review required: '+', '.join(drift))

def program_files():
    return bundle.components(bundle.sources(),bundle.parameters('storage.example.test','192.168.56.1','192.168.56.2'))[0]

def reverse(old,new):
    # Store only replaced lines for the first release which manages a file.
    import difflib,base64
    a,b=new.splitlines(True),old.splitlines(True)
    return [[i,j,base64.b64encode(b''.join(b[u:v])).decode('ascii')]
            for op,i,j,u,v in difflib.SequenceMatcher(None,a,b,autojunk=False).get_opcodes() if op!='equal']

def restore_program(key,new,edits):
    import base64
    lines=new.splitlines(True)
    for i,j,text in reversed(edits):
        r.require(0<=i<=j<=len(lines),'return data')
        lines[i:j]=[base64.b64decode(text,validate=True)]
    raw=b''.join(lines)
    r.require(r.digest(raw)==r.DEFAULTS[key],'untrusted previous code '+key)
    return raw

def release(tag):
    version(tag)
    before=json.loads((HERE/'release_base.json').read_bytes())
    r.require(r.scope(before),'release baseline')
    root,windows=bundle.components(bundle.sources(),bundle.parameters('storage.example.test','192.168.56.1','192.168.56.2'))
    check_coverage(root,windows,tag)
    edits=json.loads((HERE/'release_extensions.json').read_bytes())
    changed={k for k,h in r.DEFAULTS.items() if k not in before and r.digest(root[path(k)])!=h}
    r.require(changed==set(edits),'missing or stale reverse data '+str(sorted(changed^set(edits))))
    r.require(b"RELEASE='"+tag.encode()+b"'" in root['guard/panel/preferences.py'],'version')
    rows={}
    hashes={}
    for k in sorted(changed):
        rows['return/'+k]=restore_program(k,root[path(k)],edits[k])
        before[k]=r.DEFAULTS[k]
    for k in sorted(before):
        raw=root[path(k)]
        if k==r.TRANSFER:
            raw,n=re.subn(rb'(?m)^USB_ADDRESS = os\.environ\.get\("TID_USB_ADDRESS", ""\)\nUSB_SUBNET = [^\n]+$',r.LOCAL,raw)
            r.require(n==1,'USB template')
        if k in r.ORIGINS:r.require(raw.count(r.SITE)==r.ORIGINS[k][1],'Storage template')
        r.require(b'192.168.56.' not in raw and (k in r.ORIGINS or b'.example.test' not in raw),'unresolved settings')
        rows['program/'+k]=raw
        hashes[k]=r.digest(raw)
    check_release_catalogue.validate_files(rows)
    manifest=dict(product='TID-Guard',schema=1,build=tag,before=before,after=hashes)
    extra=compat(tag)
    if extra:manifest.update(schema=2,compatible=extra)
    if set(before)!=r.KEYS:
        rows['support/updater.pyz']=helper()
        manifest.update(schema=3,compatible=extra,introduced=sorted(changed),engine=r.digest(rows['support/updater.pyz']))
    r.validate_manifest(manifest)
    rows['manifest.json']=r.encode(manifest)
    raw=r.packed(rows)
    with r.zipfile.ZipFile(r.io.BytesIO(raw)) as z:r.layout(z,tag)
    r.require(len(raw)<=4*1024**2,'package too large')
    return raw
def helper():
    names=['program_scope','release_public','release_client','release_manager','release_shared','transaction','inventory','tid_update_ui','update_preference']
    files={n+'.py':(HERE/(n+'.py')).read_bytes().replace(b'\r\n',b'\n') for n in names}
    files['__main__.py']=b'from release_manager import main\nmain()\n'
    for k,v in files.items():compile(v,k,'exec')
    check_release_catalogue.validate_files(files)
    return r.packed(files)
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('tag')
    parser.add_argument('out',type=Path)
    parser.add_argument('--unsigned',action='store_true',help='offline signing input only')
    args=parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    if args.tag=='panel' and args.unsigned:args.tag=panel_tag()
    raw=release(args.tag)
    if args.unsigned:
        (args.out/'unsigned.bin').write_bytes(raw)
    else:
        from release_signature import SIGNATURE,SIGNED_TAG
        r.require(args.tag==SIGNED_TAG,'publisher signature missing for this version')
        Ed25519PublicKey.from_public_bytes(PUBLIC).verify(SIGNATURE,r.KEY+raw)
        (args.out/'TID-Update.zip').write_bytes(raw)
        (args.out/'TID-Update.zip.sig').write_bytes(SIGNATURE)
        (args.out/'TID-Release.pyz').write_bytes(helper())
    print('TID release',args.tag,r.digest(raw),'loader',r.digest(helper()))
if __name__=='__main__':main()
