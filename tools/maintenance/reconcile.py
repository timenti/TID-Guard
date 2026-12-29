"""Reconcile a board manifest by exact content. No deployment, no device credentials."""
import collections, hashlib, io, json, os, re, sys, tarfile, zipfile
from pathlib import Path
from inventory import file_hash
HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
ROOT=REPO.parent
B=ROOT/'TID-backups'
OUT=B/'maintenance-r25'
PIN='ceff31c52019db1dd77191f671d1956684e0bb9399bec5397d9d0978417cdd2b'
def match(out=OUT):
    if file_hash(out/'board.json')!=PIN:raise ValueError('inventory')
    rows=json.loads((out/'board.json').read_bytes())['files']
    need=collections.defaultdict(list)
    for k,v in rows.items():need[v[0]].append(k)
    lengths={v[1] for v in rows.values()}
    names={Path(k).name for k in rows}|{'mcp_extra.py','tid_host_media.py','usr18.zip','guard_monitors-r22.py','live_match.py'}
    origins={}
    dest=out/'matched'
    def add(blob,src):
        h=hashlib.sha256(blob).hexdigest()
        if h not in need:return
        for key in need.pop(h):
            p=dest/key
            p.parent.mkdir(parents=True,exist_ok=True)
            if p.exists():
                if file_hash(p)!=h:raise ValueError(key)
            else:
                with p.open('xb') as f:f.write(blob)
            origins[key]=src
    def consider(blob,src):
        add(blob,src)
        if src.endswith(('.py','.js','.css','.html','.cs','.ps1','.txt','.toml')):
            if b'\r\n' in blob:add(blob.replace(b'\r\n',b'\n'),src+' LF')
            else:add(blob.replace(b'\n',b'\r\n'),src+' CRLF')
    def include(n):
        return Path(n).name in names and not re.search(r'(?:^|/)(?:private|credentials|personal|keys|secrets|profiles|\.git|node_modules)(?:/|$)',n,re.I)
    def tree(folder):
        for d,dirs,files in os.walk(folder):
            dirs[:]=sorted(n for n in dirs if not n.startswith(('.','__','edge-','sing-box-')) and n not in ('node_modules','maintenance-r25','before-engine','venv','profiles') and not (Path(d)/n).is_symlink())
            for n in sorted(files):
                f=Path(d)/n
                if include(f.as_posix()) and not f.is_symlink() and f.stat().st_size<=96*1024**2:
                    consider(f.read_bytes(),f.relative_to(ROOT).as_posix())
    for folder in [REPO/'server',REPO/'guard/panel',REPO/'storage',REPO/'guard/portable/ui',REPO/'guard',REPO/'windows',B/'portable-r25/candidate',B/'panel-usr-1/ready',B/'accept-20261227',B/'accept-20261226',ROOT/'TID-PC-Access-v5',ROOT/'NanoKVM-StableView']:
        tree(folder)
    archives=[B/'portable-r25/TID-R25-d1bc1e6d87e6.zip']
    for d in [B/'panel-usr-1/ready',B/'accept-20261227',B/'accept-20261226']:
        archives+=sorted(f for f in d.rglob('*.zip') if re.fullmatch(r'(?:tid-|panel|usr|nanokvm-|before|mcp-|baseline|source|v5-)[a-zA-Z0-9._-]+',f.name,re.I) and not re.search('private|credential|secret|personal',f.name,re.I))
    for f in archives:
        if not zipfile.is_zipfile(f):continue
        with zipfile.ZipFile(f) as z:
            for a in z.infolist():
                if include(a.filename) and a.file_size<=96*1024**2 and not a.flag_bits&1:
                    consider(z.read(a),f.relative_to(ROOT).as_posix()+'!'+a.filename)
    for f in sorted(ROOT.glob('TID-*/tid-guard-*.tar.gz')):
        with tarfile.open(f) as t:
            for a in t:
                if a.isfile() and include(a.name) and a.size<16*1024**2:consider(t.extractfile(a).read(),f.relative_to(ROOT).as_posix()+'!'+a.name)
    missing=sorted(k for keys in need.values() for k in keys)
    (out/'matches.json').write_text(json.dumps(dict(matches=origins,missing=missing),ensure_ascii=False,indent=2,sort_keys=True)+'\n','utf8')
    print('Exact:',len(origins),'of',len(rows))
    print('Unmatched:',len(missing),*missing,sep='\n')
if __name__=='__main__':match()
