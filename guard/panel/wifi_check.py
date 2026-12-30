"""Health of the two installed tunnels. Loopback only. No ingress, DNS or external requests."""
import json,os,time,subprocess
from pathlib import Path
STATES=('ok','no','wait','unknown')
EMPTY=('wait','wait')
ERROR=('unknown','unknown')
WORKER=('/usr/bin/systemd-run','--quiet','--wait','--collect','--pipe',
        '-p','DynamicUser=yes','-p','NoNewPrivileges=yes','-p','ProtectSystem=strict',
        '-p','ProtectHome=yes','-p','PrivateTmp=yes','-p','RestrictAddressFamilies=AF_INET AF_UNIX',
        '-p','CapabilityBoundingSet=','-p','IPAddressDeny=any','-p','IPAddressAllow=localhost','-p','RuntimeMaxSec=6s','-p','TasksMax=16',
        '-p','Requisite=tid-panel.service','-p','PartOf=tid-panel.service','-p','After=tid-panel.service',
        '/usr/bin/python3','-IB','-')

def health(j,now,changed_at):
    from datetime import datetime
    if j.get('component')!='control-plane':return 'unknown'
    d=j.get('details') or {}
    if d.get('consecutive_failures',0)>0:return 'no'
    if j.get('status')!='ok' or not d.get('last_success'):return 'wait' if now-changed_at<12 else 'no'
    last=datetime.fromisoformat(d['last_success'].replace('Z','+00:00')).timestamp()
    if last>now+2:return 'unknown'
    if last<=changed_at:return 'wait' if now-changed_at<12 else 'no'
    return 'ok' if now-last<=15 else 'no'

def evidence_status(j,now,changed_at=0):
    if not isinstance(j,dict) or j.get('component')!='control-plane':return 'unknown'
    data=j.get('details')
    if not isinstance(data,dict):return 'unknown'
    failures=data.get('consecutive_failures')
    if type(failures) is not int or failures<0:return 'unknown'
    if failures and j.get('status') in ('error','unhealthy','degraded','unavailable','failed'):return 'offline'
    return 'ok' if not failures and health(j,now,changed_at)=='ok' else 'unknown'

def local(service,changed_at,evidence=False,*,observation=None):
    import pwd,http.client
    web=service=='site'
    uid=pwd.getpwnam('timenti-nanokvm-tunnel' if web else 'timenti-mcp').pw_uid
    if uid==0:return 'unknown'
    ports=[int(f[1].split(':')[1],16) for f in (line.split() for line in Path('/proc/net/tcp').read_text().splitlines()[1:])
           if f[3]=='0A' and f[1].startswith('0100007F:') and f[7]==str(uid)]
    if not ports:return 'no'
    if len(ports)!=1:return 'unknown'
    # No redirects or authentication headers. Never inspect a user's session.
    port=ports[0]
    c=http.client.HTTPConnection('127.0.0.1',port,timeout=.55)
    try:
        c.request('GET','/ready' if web else '/health/control-plane')
        response=c.getresponse()
        if not web and observation is not None:
            if response.status not in (200,503):return 'unknown'
            try:body=json.loads(response.read(16384))
            except ValueError:return 'no' if response.status==503 else 'unknown'
            now=time.time()
            status=evidence_status(body,now,changed_at)
            if status=='offline':
                observation[0]=failure_time(body,changed_at,now)
            if response.status==503:return 'no'
            signal=health(body,now,changed_at)
            if signal=='ok':
                if status!='ok':return 'unknown'
                observation[1]=evidence_status(body,now,observation[1])=='ok'
            return signal
        if evidence:
            if web:
                return {200:'ok',503:'offline'}.get(response.status,'unknown')
            if response.status not in (200,503):return 'unknown'
            return evidence_status(json.loads(response.read(16384)),time.time(),changed_at)
        if response.status==503:return 'no'
        if response.status!=200:return 'unknown'
        if web:return 'ok'
        return health(json.loads(response.read(16384)),time.time(),changed_at)
    finally:c.close()

def failure_time(body,cut,now):
    """Only explicit failures of attempts after activation can accelerate a retry."""
    from datetime import datetime
    try:
        details=body['details']
        if evidence_status(body,now,cut)!='offline':return 0
        stamp=datetime.fromisoformat(details['last_attempt'].replace('Z','+00:00'))
        if stamp.tzinfo is None:return 0
        value=stamp.timestamp()
        if cut<value<=now and now-value<15:return value
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,OSError):pass
    return 0

def client_snapshot(since,cut):
    """One local read per component, reporting no response contents or identifiers."""
    observation=[0,cut]
    answer=[]
    for service in ('site','mcp'):
        try:value=local(service,since,observation=observation)
        except (TimeoutError,ConnectionError,KeyError):value='no'
        except Exception:value='unknown'
        answer.append(value)
    return [*answer,observation[0],observation[1] is True and answer[1]=='ok']

def sample(changed_at,evidence=False):
    answer=[]
    for service in ('site','mcp'):
        try:value=local(service,changed_at,evidence)
        except (TimeoutError,ConnectionError,KeyError):value='no'
        except Exception:value='unknown'
        answer.append('unknown' if evidence and value=='no' else value)
    return tuple(answer)

def _panel_worker():
    # The vendor launcher runs TID inside kvmcomm after an intentional
    # exit from the dedicated panel. Only bind the passive display probe
    # to this unit when the calling process actually belongs to it.
    try:
        scopes=Path('/proc/self/cgroup').read_text('ascii').splitlines()
    except (OSError,ValueError):
        return WORKER
    if not any(row in ('0::/system.slice/kvmcomm.service',
                       '1:name=systemd:/system.slice/kvmcomm.service') for row in scopes):
        return WORKER
    return tuple(arg.replace('=tid-panel.service','=kvmcomm.service') for arg in WORKER)

def run_check(since,evidence=False):
    # The panel remains AF_UNIX only. The worker has no executable path or URL
    # supplied by the user; systemd assigns it a temporary unprivileged UID.
    src=Path(__file__).read_bytes()
    worker=WORKER if evidence else _panel_worker()
    proc=subprocess.run([*worker,str(float(since)),'evidence' if evidence else 'display'],input=src,stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,timeout=9,check=True)
    if not proc.stdout.strip():raise ValueError('inactive panel owner')
    row=json.loads(proc.stdout)
    if not isinstance(row,list):raise ValueError('bad result')
    row=tuple(row)
    permitted=('offline','unknown','ok') if evidence else STATES
    if len(row)!=2 or any(v not in permitted for v in row):raise ValueError('bad result')
    return row

if __name__=='__main__':
    import sys
    if os.geteuid()==0 or len(sys.argv)!=3 or sys.argv[2] not in ('evidence','display'):sys.exit(2)
    print(json.dumps(sample(float(sys.argv[1]),sys.argv[2]=='evidence')))
