"""Read active TID program files only. No configuration, login or data directories."""
import hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path
from collections import Counter

PREFIX = Path('/usr/local/libexec')
GUARD = PREFIX/'timenti-session-guard'
ROOTS = {'guard': GUARD/'current','panel': Path('/userapp/TID'),
         'mcp': PREFIX/'timenti-nanokvm','storage': PREFIX/'timenti-exchange',
         'usr': PREFIX/'tid-usr', 'portable': Path('/usr/local/lib/tid-portable')}
SINGLE = {'manager/tid-release.pyz': PREFIX/'tid-release.pyz',
          'host/TID-Host.img': Path('/var/lib/tid-host-media/TID-Host.img'),
          'host/tid-host-media.py': PREFIX/'tid-host-media.py'}
SERVICE = Path('/etc/systemd/system')
SUFFIXES={'.py','.js','.css','.html','.svg','.ico','.woff2','.woff','.png','.cs','.ps1','.wasm','.ttf','.jpg','.webp','.mp4'}
SPECIAL={'UPSTREAM_LICENSE','hold','switch.zip','sing-box','libcronet.so','LICENSE',
         'tid-portable.service.in','base-deps.json','material-license.txt','app.toml'}
def file_hash(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for buf in iter(lambda:f.read(262144),b''): h.update(buf)
    return h.hexdigest()
def listed(group,relative):
    if not re.fullmatch(r'[A-Za-z0-9._/-]+',relative) or '..' in relative or relative.startswith('/'): return False
    parts=relative.split('/')
    if len(parts)>1 and parts[0] not in {'guard':('web','exchange','physical'),'panel':('apps','art'),
         'storage':('web','windows'),'mcp':('windows-jobs',)}.get(group,()):return False
    return Path(relative).suffix.lower() in SUFFIXES or parts[-1] in SPECIAL
def directory_paths():
    for group,folder in ROOTS.items():
        folder=folder.resolve(strict=True)
        if group=='guard' and folder.parent!=GUARD/'releases':raise ValueError('release')
        if group!='guard' and folder!=ROOTS[group]:raise ValueError(group)
        for base,dirs,files in os.walk(folder):
            dirs[:]=[d for d in dirs if not d.startswith(('.','__')) and listed(group,(Path(base)/d/'x.py').relative_to(folder).as_posix())]
            for f in files:
                p=Path(base)/f
                rel=p.relative_to(folder).as_posix()
                if listed(group,rel):yield group+'/'+rel,p
    yield from SINGLE.items()
def service_names():
    s=subprocess.check_output(['systemctl','list-units','--all','--plain','--no-legend','--no-pager','tid-*.service','timenti-*.service'],text=True,timeout=10)
    return {f[0]:f[2] for f in map(str.split,s.splitlines()) if len(f)>3 and re.fullmatch(r'(?:tid|timenti)-[a-z0-9-]+\.service',f[0])}
def collect():
    records={}
    links=[]
    for key,p in sorted(directory_paths()):
        st=p.lstat()
        if not stat.S_ISREG(st.st_mode) or p.resolve()!=p:
            links.append(key)
            continue
        sig=file_hash(p)
        if (st.st_ino,st.st_mtime_ns)!=(p.stat().st_ino,p.stat().st_mtime_ns):raise ValueError('changed '+key)
        records[key]=[sig,st.st_size,stat.S_IMODE(st.st_mode),st.st_uid,st.st_gid,st.st_nlink]
    units=service_names()
    # Record hashes only. Never copy or print unit text.
    unit_hashes={name:file_hash(SERVICE/name) for name in units if (SERVICE/name).is_file() and (SERVICE/name).resolve()==SERVICE/name}
    return dict(schema=1,guard=(GUARD/'current').resolve().name,files=records,links=links,
                units=units,unit_hashes=unit_hashes)
def export(name):
    if not re.fullmatch(r'tid-report-[a-f0-9]{12}\.json',name):raise ValueError('name')
    folder=Path('/var/lib/timenti-kvm-files')
    if folder.resolve()!=folder or len(list(folder.iterdir()))>=510:raise ValueError('folder')
    if (Path('/var/lib/timenti-kvm-archive')/name).exists():raise ValueError('exists')
    data=collect()
    blob=json.dumps(data,sort_keys=True,separators=(',',':')).encode('ascii')
    if len(blob)>126*1024:raise ValueError(len(blob))
    uid,gid=folder.stat().st_uid,folder.stat().st_gid
    with (folder/name).open('xb') as f:
        os.fchmod(f.fileno(),0o600)
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
        os.fchown(f.fileno(),uid,gid)
    print(name,len(blob),hashlib.sha256(blob).hexdigest())
    print(dict(Counter(k.split('/')[0] for k in data['files'])),len(data['links']),'links')
if __name__=='__main__':
    if not sys.flags.isolated or os.geteuid()!=0 or len(sys.argv)!=2:raise SystemExit(2)
    export(sys.argv[1])
