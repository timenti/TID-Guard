"""Parse binaries' source companions, never execute a service or an install script."""
from pathlib import Path
import collections
import csv
import hashlib
import io
import subprocess
import tempfile
import zipfile

def scan(repo, tree, board, out):
    with tempfile.TemporaryDirectory() as work:
        parser=Path(work)
        rows={}
        seen={}
        known={'.py','.js','.cjs','.mjs','.ps1','.cs','.sh','.cmd','.css','.html'}
        def inspect(name,raw):
            ext=Path(name).suffix.lower()
            if ext not in known:return
            digest=hashlib.sha256(raw).hexdigest()
            if (ext,digest) not in seen:
                status='syntax'
                if ext=='.py':
                    compile(raw,name,'exec')
                elif ext in {'.cjs','.js','.mjs'}:
                    kind='commonjs' if ext=='.cjs' else 'module'
                    p=subprocess.run(['node','--check','--input-type='+kind],input=raw,capture_output=True,timeout=12)
                    if p.returncode:raise ValueError(name)
                elif ext in {'.cs','.ps1'}:
                    (parser/(digest+ext)).write_bytes(raw)
                else:status='inventory'
                seen[ext,digest]=status
            rows[name]=(ext,digest,seen[ext,digest],len(raw.splitlines()))
        for f in repo.rglob('*'):
            if f.is_file():inspect('source/'+f.relative_to(repo).as_posix(),f.read_bytes())
        for key in board:
            path=tree/key
            if not path.exists():continue
            inspect('candidate/'+key,path.read_bytes())
            if key=='usr/switch.zip':
                with zipfile.ZipFile(path) as z:
                    for part in z.namelist():inspect('candidate/USR/'+part,z.read(part))
        subprocess.run(['pwsh','-NoProfile','-NonInteractive','-ExecutionPolicy','RemoteSigned','-File',
                        str(repo/'tools/maintenance/syntax26.ps1'),work],check=True,timeout=60)
        with (out/'inventory.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.writer(f,delimiter=';')
            w.writerow(['Файл','Тип','SHA256','Проверка','Строк'])
            for k,v in sorted(rows.items()):w.writerow([k,*v])
        return {kind:dict(collections.Counter(ext for (ext,_),state in seen.items() if state==kind))
                for kind in ('syntax','inventory')}
