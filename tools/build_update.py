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

def release(tag):
    version(tag)
    before=json.loads((HERE/'release_base.json').read_bytes())
    r.require(set(before)==r.KEYS,'release baseline')
    source=bundle.sources()
    root=bundle.components(source,bundle.parameters('storage.example.test','192.168.56.1','192.168.56.2'))[0]
    r.require(b"RELEASE='"+tag.encode()+b"'" in root['guard/panel/preferences.py'],'version')
    rows={}
    hashes={}
    for k in sorted(r.KEYS):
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
    rows['manifest.json']=r.encode(manifest)
    return r.packed(rows)
def helper():
    names=['release_public','release_client','release_manager','release_shared','transaction','inventory','tid_update_ui','update_preference']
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
