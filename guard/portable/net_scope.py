"""Physical-panel policy. Guard cannot grant network permissions."""
from pathlib import Path
import tempfile,hashlib,stat,os,json,re
FILE=Path('/var/lib/tid-panel/vpn-networks.json')
OFF=(False,frozenset())
HOLD=Path('/usr/local/lib/tid-portable/hold')
def held():
    try:HOLD.lstat()
    except FileNotFoundError:return False
    except OSError:return True
    return True
def token(raw):
    if type(raw) is not bytes or not 1<=len(raw)<=32:raise ValueError('ssid')
    return hashlib.sha256(b'TID-NET25\0'+raw).hexdigest()
def valid_dir():
    d=FILE.parent
    if d.resolve()!=d or FILE.is_symlink():return False
    return os.name!='posix' or (d.stat().st_uid==os.geteuid() and not d.stat().st_mode&0o022)
def read():
    if held():return OFF
    try:
        if not valid_dir():return OFF
        st=FILE.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_size>40000 or st.st_nlink!=1 or
                (os.name=='posix' and (st.st_uid!=os.geteuid() or st.st_mode&0o077))):return OFF
        obj=json.loads(FILE.read_bytes())
        if set(obj)!={'master','nets'} or type(obj['master']) is not bool:return OFF
        nets=obj['nets']
        if type(nets) is not list or len(nets)>512 or not all(type(v) is str and re.fullmatch('[a-f0-9]{64}',v) for v in nets):return OFF
        return obj['master'],frozenset(nets)
    except (OSError,ValueError,TypeError,RecursionError):return OFF
def effective(configured,identity,policy=None):
    master,allowed=read() if policy is None else policy
    if not master or not identity or identity not in allowed:return 'off'
    return configured if configured in ('auto','always') else 'off'
def save(master,nets,permit):
    if held() or not permit() or type(master) is not bool or len(nets)>512 or not all(re.fullmatch('[a-f0-9]{64}',v) for v in nets):
        raise PermissionError()
    FILE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not valid_dir():raise PermissionError()
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=FILE.parent,delete=False) as out:
            tmp=Path(out.name)
            out.write(json.dumps(dict(master=master,nets=sorted(nets))).encode())
            out.flush();os.fsync(out.fileno())
        if not permit():raise PermissionError()
        os.replace(tmp,FILE)
        if os.name=='posix':
            fd=os.open(FILE.parent,os.O_DIRECTORY|os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
        if read()!=(master,frozenset(nets)):raise OSError()
    finally:
        if tmp:tmp.unlink(missing_ok=True)
def toggle_master(permit):
    master,nets=read()
    save(not master,nets,permit)
def set_network(raw,on,permit):
    master,nets=read()
    value=token(raw)
    if on!=(value in nets):save(master,nets|{value} if on else nets-{value},permit)
def ordered(profiles,active,policy):
    saved={raw for raw,_ in profiles.values() if type(raw) is bytes and 0<len(raw)<=32}
    return sorted(saved,key=lambda raw:(token(raw) not in policy[1],raw!=active,raw.lower(),raw))

