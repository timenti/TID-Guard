"""Freeze a private application mirror and its development inputs. Never publish this kit."""
from pathlib import Path
import argparse, hashlib, json, os, re, subprocess, tempfile, zipfile
from inventory import file_hash
from reconcile import PIN, OUT, REPO, B

def require(test, label):
    if not test:
        raise ValueError(label)

def private_archive(out, items):
    digests={}
    for key,p in items.items():
        require(p.is_file() and p.absolute()==p.resolve() and not p.is_symlink(),key)
        require(not key.startswith('/') and '..' not in key.split('/') and '\\' not in key,key)
        digests[key]=file_hash(p)
    manifest=json.dumps(digests,sort_keys=True,indent=2).encode()+b'\n'
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        dst=Path(tmp)/'archive.zip'
        with zipfile.ZipFile(dst,'x') as z:
            for k in sorted([*items,'contents.json']):
                info=zipfile.ZipInfo(k,(2026,12,28,12,0,0))
                info.create_system=3
                info.external_attr=0o100600<<16
                info.compress_type=zipfile.ZIP_DEFLATED
                z.writestr(info,manifest if k=='contents.json' else items[k].read_bytes())
        check(dst)
        if out.exists():
            require(file_hash(out)==file_hash(dst),'different snapshot already exists')
        else:
            os.replace(dst,out)
    print(out.name,len(items),file_hash(out))

def check(path):
    with zipfile.ZipFile(path) as z:
        hashes=json.loads(z.read('contents.json'))
        require(len(z.namelist())==1+len(hashes) and set(z.namelist())==set(hashes)|{'contents.json'},'index')
        for k,h in hashes.items():
            require(not k.startswith('/') and '..' not in k.split('/') and '\\' not in k and ':' not in k,k)
            with z.open(k) as f:
                digest=hashlib.sha256()
                for b in iter(lambda:f.read(262144),b''):
                    digest.update(b)
                require(digest.hexdigest()==h,k)
        if 'board.json' in hashes:
            require(hashes['board.json']==PIN,'wrong baseline')
            files=json.loads(z.read('board.json'))['files']
            sources=json.loads(z.read('sources.json'))
            reserved=set(sources['board_only'])
            require(len(reserved)==5 and all(k.startswith('guard/test_') for k in reserved),'reserved')
            require(set(files)-reserved==set(sources['locations']),'missing source')
            for k in set(files)-reserved:
                require(hashes['matched/'+k]==files[k][0],k)
        print('VERIFIED',len(hashes))

def freeze(out, version='R25'):
    require(re.fullmatch(r'R[0-9]{2,5}(?:\.[0-9]{1,3})?',version),'version')
    require(file_hash(OUT/'board.json')==PIN,'board')
    source=json.loads((OUT/'sources.json').read_bytes())
    exact={n:OUT/n for n in ('board.json','sources.json','matches.json')}
    exact.update({'matched/'+k:OUT/'matched'/k for k in source['locations']})
    if version=='R25':
        private_archive(out/'TID-R25-programs.zip',exact)
    else:
        require(file_hash(OUT/'TID-R25-programs.zip')=='0fd7906cc96299fda95b313e650efcf671ae63ca93cc727331e8e584d1e9824a','base kit')
    files=subprocess.check_output(['git','-C',str(REPO),'ls-files','-co','--exclude-standard','-z']).decode().split('\0')
    types={'.py','.cs','.ps1','.md','.html','.js','.css','.cmd','.sh','.yml','.cjs','.mjs',
           '.png','.gif','.svg','.ico','.mp4','.txt','.sha256'}
    fixed={'tid','.gitignore','.gitattributes','guard/UPSTREAM_LICENSE','deploy/timenti-kvm-extra-pc-access-v5.conf',
           'guard/portable/ui_base.json','guard/portable/visual_reference.json','guard/portable/tid-portable.service.in'}
    catalogue='docs/windows-shortcuts.json'
    fixed.add(catalogue)
    files.append(catalogue)
    for d in ('guard/portable','windows','tools','server','tests','deploy','guard/web/assets','guard/panel'):
        files.extend(p.relative_to(REPO).as_posix() for p in (REPO/d).rglob('*') if p.is_file())
    kit={}
    for k in sorted(set(files)-{''}):
        p=REPO/k
        if not p.is_file() or set(Path(k).parts)&{'build','bin','vendor','node_modules','obj','__pycache__'}:
            continue
        if p.suffix.lower() not in types and k not in fixed:
            continue
        require(not re.search(r'(^|/)(\.env|\.tmp|private/|credentials/|secrets/)',k,re.I),k)
        if p.suffix.lower() not in ('.png','.gif','.ico','.mp4'):
            require(not re.search(rb'(?i)-----BEGIN [\w ]*PRIVATE KEY|(?:password|bearer|secret|private_key|token|api_key|totp_seed)\s*[:=]\s*["\x27][^"\x27 \r\n]{12,}["\x27]|(?:postgres|mysql|https?)://[^/\s:]+:[^/\s]+@|otpauth://totp/[a-zA-Z0-9._-]{4,}\?secret=[A-Z2-7]{12,}',p.read_bytes()),'review '+k)
        kit['TID-Guard/'+k]=p
    for k in ('panel-usr-1/ready/r24/R24-source.zip','portable-r25/R25-source.zip'):
        p=B/k
        with zipfile.ZipFile(p) as z:
            require(z.testzip() is None,k)
        kit['TID-backups/'+k]=p
    v5={k for k in source['locations'] if k.startswith('mcp/pc_') and k.endswith('_v5.py')}
    require(len(v5)==6,'V5 count')
    for k in v5:
        require(file_hash(kit['TID-Guard/server/'+Path(k).name])==file_hash(exact['matched/'+k]),k)
    rows=json.loads(kit['TID-Guard/'+catalogue].read_bytes())
    require(rows and len({row['id'] for row in rows})==len(rows),'shortcut catalogue')
    private_archive(out/f'TID-{version}-source.zip',kit)

if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--check',type=Path,nargs='+')
    args.add_argument('--out',type=Path,default=OUT)
    args.add_argument('--version',default='R25')
    options=args.parse_args()
    if options.check:
        for p in options.check:
            check(p)
    else:
        freeze(options.out.resolve(),options.version)

