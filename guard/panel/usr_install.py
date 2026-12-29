"""Install a verified local button daemon. Never clear a latched incident."""
import os,sys,stat,subprocess,tempfile,shutil,time,hashlib,zipfile,fcntl,socket
from pathlib import Path
import usr_agent as a
from usr_agent import check,ctl,PERMIT,STATE
here=Path('/root/lcd-b31b3c19')
backup=Path('/var/backups/tid-lcd-b31b3c19')
folder=Path('/etc/systemd/system')
app=Path('/usr/local/libexec/tid-usr')
install_path=app/'switch.zip'
boot='tid-usr-boot.service'
watch='tid-usr.service'
boot_unit=f"""[Unit]
Description=TID USR persisted local isolation
DefaultDependencies=no
After=local-fs.target systemd-modules-load.service
Before=sysinit.target network-pre.target
RequiresMountsFor=/var/lib/tid-usr /usr/local/libexec/tid-usr
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IBu {install_path} boot
RemainAfterExit=yes
UMask=0077
TimeoutStartSec=24
[Install]
WantedBy=sysinit.target
"""
watch_unit=f"""[Unit]
Description=TID local USR physical switch
After=tid-usr-boot.service kvmcomm.service tid-panel.service
Wants=tid-usr-boot.service
StartLimitIntervalSec=0
[Service]
ExecStart=/usr/local/bin/python3 -IBu {install_path}
Restart=always
RestartSec=1
UMask=0077
Nice=3
[Install]
WantedBy=multi-user.target
"""
drop=f"""[Unit]
After={boot}
ConditionPathExists={PERMIT}
"""
units={folder/boot:boot_unit,folder/watch:watch_unit}
for name in a.SERVICES:units[folder/(name+'.service.d')/'80-tid-usr.conf']=drop
def put(f,data,mode):
    f.parent.mkdir(parents=True,exist_ok=True)
    with f.open('xb') as h:
        h.write(data);os.fchmod(h.fileno(),mode);h.flush();os.fsync(h.fileno())
def check_ready():
    check(Path('/proc/device-tree/model').read_bytes().strip(b'\x00\n')==b'NanoKVM-Pro','board')
    check((here/'physical-ok').read_text()=='LinuxKeyMonitor3:98\n' and a.button() is False,'physical test')
    check(not STATE.exists() and not app.exists() and not PERMIT.parent.exists(),'not a fresh install')
    check(all(not x.exists() and not x.is_symlink() and x.parent.resolve()==x.parent for x in units),'existing file')
    check(all(not a.hooks(t)[2] for t in a.TOOLS),'foreign isolation rules')
    check(a.started(a.SERVICES),'not all services active')
    a.check_schema(a.DB)
    a.readiness()
    print('precheck OK: button, two independent address families, device-store schema, all services',flush=True)
def precheck():
    check_ready()
    for tool in a.TOOLS:
        # --test constructs the ruleset but never commits it.
        test=b'*filter\n:TID_USR_LOCAL - [0:0]\n-A TID_USR_LOCAL -j DROP\n-I INPUT 1 ! -i lo -j TID_USR_LOCAL\n-I OUTPUT 1 ! -o lo -j TID_USR_LOCAL\n-I FORWARD 1 -j TID_USR_LOCAL\nCOMMIT\n'
        subprocess.run([tool+'-restore','--test','--noflush'],input=test,check=True,timeout=10)
        check(not a.hooks(tool)[2],'unexpected test write')
    with tempfile.TemporaryDirectory(dir=here) as tmp:
        d=Path(tmp)
        for key in (boot,watch):(d/key).write_text(units[folder/key])
        r=subprocess.run(['systemd-analyze','verify',str(d/boot),str(d/watch)],capture_output=True,timeout=30)
        if r.returncode:print(r.stderr.decode(errors='replace')[-550:]);raise RuntimeError('units')
    print('IPv4+IPv6 syntax and service ordering OK; no production rules applied')
def live_config():
    check(a.valid_marker() and PERMIT.exists() and not any(a.hooks(t)[2] for t in a.TOOLS),'locked or partial incident')
def rollback():
    # An incident is never reverted by an installer, a timer, or a CLI.
    if (STATE/'isolation').exists():
        live_config()
    check(not (here/'usr-armed').exists(),'normal uninstall requires a separate maintenance window')
    if install_path.exists():
        ctl('stop',watch) if (folder/watch).exists() else None
        if (STATE/'isolation').exists():live_config()
        for u in (watch,boot):
            if (folder/u).exists():subprocess.run(['systemctl','disable','--now',u],timeout=18,check=False)
        for f,txt in units.items():
            if f.is_file() and not f.is_symlink() and f.read_bytes()==txt.encode():f.unlink()
        ctl('daemon-reload')
        if a.valid_marker():
            (STATE/'isolation').unlink()
            STATE.rmdir()
        PERMIT.unlink(missing_ok=True)
        if PERMIT.parent.exists():PERMIT.parent.rmdir()
        if install_path.read_bytes()==(backup/'switch.zip').read_bytes():
            install_path.unlink();app.rmdir()
    print('USR installation reverted')
def activate():
    precheck()
    check((here/'success').exists(),'LCD must be active')
    checksum=lambda p:hashlib.sha256(p.read_bytes()).digest()
    put(backup/'switch.zip',Path(sys.argv[0]).read_bytes(),0o600)
    app.mkdir(mode=0o700)
    try:
        put(install_path,(backup/'switch.zip').read_bytes(),0o600)
        check(checksum(install_path)==checksum(Path(sys.argv[0])),'installation')
        STATE.mkdir(mode=0o700);PERMIT.parent.mkdir(mode=0o700)
        a.Latch(STATE,None,None).persist(b'local-open-v1\n')
        a.permit()
        for f,s in units.items():put(f,s.encode(),0o644)
        ctl('daemon-reload')
        ctl('enable',boot,watch)
        ctl('start',boot)
        live_config()
        ctl('start',watch)
        time.sleep(3)
        check(a.started((boot,watch)) and ctl('show','-p','NRestarts','--value',watch)=='0','button service')
        live_config()
        check(a.started(a.SERVICES) and a.button() is False,'local validation')
        put(here/'usr-armed',b'1',0o600)
        print('USR armed. Open network unchanged.')
    except BaseException:
        rollback()
        raise
if __name__=='__main__':
    check(sys.flags.isolated and os.geteuid()==0,'service user')
    os.umask(0o022)
    if Path(sys.argv[0])==install_path:
        if sys.argv[1:]==['boot']:a.boot()
        elif not sys.argv[1:]:
            sys.path.extend(['/userapp/TID','/userapp/TID/apps/Guard'])
            a.serve()
        else:raise SystemExit(2)
    elif sys.argv[1:]==['precheck']:precheck()
    elif sys.argv[1:]==['activate']:activate()
    else:raise SystemExit(2)

