"""Build a deterministic single bundle for existing Guard appliances. Offline only."""
from pathlib import Path
import json, hashlib, zipfile, tempfile, argparse, os, sys
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import inventory as inv
import transaction as tx

def pack(out, baseline, tree, tag, sync=False):
    data=json.loads(baseline.read_bytes())
    if data['schema']!=1 or data.get('links'):raise ValueError('unsupported inventory')
    selected={}
    # A full working tree is required, apart from the tests locked on the appliance.
    for key,info in data['files'].items():
        if not tx.allowed(key):continue
        f=tree/key
        if not f.is_file() or f.resolve()!=f.absolute():raise ValueError('missing or indirect '+key)
        if f.stat().st_size>tx.LIMIT:raise ValueError(key)
        digest=inv.file_hash(f)
        if digest!=info[0] or sync:selected[key]=digest
    for p in tree.rglob('*'):
        if p.is_file():
            k=p.relative_to(tree).as_posix()
            if k not in data['files'] or (not tx.allowed(k) and inv.file_hash(p)!=data['files'][k][0]):
                raise ValueError('unsupported change '+k)
    plan=dict(schema=1,tag=tag,base=data,targets=selected)
    tx.validate(plan)
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        name=Path(tmp)/'release.zip'
        with zipfile.ZipFile(name,'w') as archive:
            def store(key,blob):
                f=zipfile.ZipInfo(key,(2026,12,28,12,0,0))
                f.compress_type=zipfile.ZIP_DEFLATED
                archive.writestr(f,blob)
            store('__main__.py',b'from transaction import main\nmain()\n')
            for n in ('inventory.py','transaction.py'):
                store(n,(HERE/n).read_bytes())
            store('update_host_media.py',(HERE.parent/'update_host_media.py').read_bytes())
            store('plan.json',tx.encode(plan))
            for key in sorted(selected):store('payload/'+key,(tree/key).read_bytes())
        with zipfile.ZipFile(name) as archive:tx.inspect(archive)
        if out.exists():
            if inv.file_hash(out)!=inv.file_hash(name):raise FileExistsError(out)
        else:os.replace(name,out)
    print(tag,len(selected),'payloads,',sum(data['files'][k][0]!=v for k,v in selected.items()),'changes',inv.file_hash(out))
if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for arg in ('baseline','tree','output'):parser.add_argument(arg,type=Path)
    parser.add_argument('--tag',required=True)
    parser.add_argument('--full',action='store_true')
    a=parser.parse_args()
    pack(a.output,a.baseline,a.tree.resolve(),a.tag,a.full)
