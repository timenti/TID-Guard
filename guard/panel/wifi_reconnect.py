"""One bounded recovery pass after a physical Wi-Fi selection.
No listener, credentials, persistent daemon or call to a public endpoint.
"""
import logging
import subprocess
import threading
import time
from pathlib import Path
import wifi_link
import wifi_status
import wifi_check

UNITS=('timenti-nanokvm-tunnel.service','timenti-openai-mcp.service')
BLOCK=('RequiredBy','BoundBy','ConsistsOf','PropagatesStopTo','RequisiteOf')
KEYS=('Id','ActiveState','SubState','MainPID','InvocationID','Job','CanStop','CanStart',
      'RefuseManualStop','RefuseManualStart','DynamicUser','Restart','Type','User','Group','TimeoutStopUSec',*BLOCK)
_lock=threading.Lock()
_generation=0
_recent={}

def allowed():
    return wifi_link.permitted() and not wifi_link.MARK.exists()

def properties(unit):
    if unit not in UNITS:raise ValueError('unit')
    raw=subprocess.check_output(['/usr/bin/systemctl','show','--all','--property='+','.join(KEYS),unit],
                                timeout=2,stderr=subprocess.DEVNULL,text=True)
    return dict(line.split('=',1) for line in raw.splitlines() if '=' in line)

def eligible(unit,p):
    if unit not in UNITS or p.get('Id')!=unit or not set(KEYS)<=p.keys():return False
    if (p['ActiveState'],p['SubState'])!=('active','running'):return False
    if not p['MainPID'].isdigit() or int(p['MainPID'])<2 or not p['InvocationID']:return False
    if p['Job'] not in ('','0') or any(p[key] for key in BLOCK):return False
    if p['Restart'] not in ('always','on-failure') or p['Type'] not in ('simple','exec','notify'):return False
    if p['RefuseManualStop']!='no' or p['RefuseManualStart']!='no':return False
    if p['CanStart']!='yes' or p['CanStop']!='yes':return False
    if unit==UNITS[1]:return p['DynamicUser']=='no'
    return (p['DynamicUser']=='yes' and p['User']==p['Group']==UNITS[0][:-8]
            and p['TimeoutStopUSec']=='5s')

def reserve_group(p):
    # DynamicUser creates the group referenced by other services. Keep a
    # separate, networkless reference during the stop/start transaction.
    # No shell, service files or persistent users. Only sleep runs here.
    import grp
    group=UNITS[0][:-8]
    if not eligible(UNITS[0],p) or not allowed():return False
    gid=grp.getgrnam(group).gr_gid
    if not 61184<=gid<=65519:return False
    name='tid-wifi-group-ref.service'
    args=['/usr/bin/systemd-run','--collect','--quiet','--service-type=exec','--unit='+name]
    for prop in ('DynamicUser=yes','User=tid-wifi-group-ref','Group='+group,
                 'PrivateNetwork=yes','PrivateDevices=yes','NoNewPrivileges=yes','CapabilityBoundingSet=',
                 'SystemCallFilter=~@network-io','ProtectHome=yes','ProtectSystem=strict','ProtectProc=invisible',
                 'PrivateTmp=yes','InaccessiblePaths=-/run -/var/lib -/userapp -/etc/kvm',
                 'RuntimeMaxSec=17s','StandardInput=null','StandardOutput=null','StandardError=null'):
        args+=['-p',prop]
    subprocess.run(args+['/usr/bin/sleep','15'],timeout=3,check=True,
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    pid=subprocess.check_output(['/usr/bin/systemctl','show','--value','-p','MainPID',name],text=True,timeout=1).strip()
    if not pid.isdigit() or int(pid)<=1:return False
    lines=Path('/proc',pid,'status').read_text().splitlines()
    def ids(field):
        return list(map(int,next(line for line in lines if line.startswith(field+':')).split()[1:]))
    uids=ids('Uid')
    return (ids('Gid')==[gid]*4 and len(uids)==4 and all(61184<=i<=65519 and i!=gid for i in uids)
            and grp.getgrnam(group).gr_gid==gid and allowed())

def exclusive_default(table):
    devices=[]
    for row in table.splitlines():
        bits=row.split()
        if len(bits)<8 or bits[1]!='00000000' or bits[7]!='00000000':continue
        if not int(bits[3],16)&1:continue
        if bits[2]=='00000000' or not int(bits[3],16)&2:return False
        devices.append(bits[0])
    return devices==['wlan0']

def snapshot(radio):
    if not allowed():return None
    raw,state=radio.current()
    if not raw:return None
    ip=state.get(b'ip_address',b'').decode('ascii','strict')
    table=Path('/proc/net/route').read_text()
    if not wifi_status.valid_host(ip,table) or not exclusive_default(table):return None
    ident=state.get(b'id')
    ap=state.get(b'bssid')
    if not ident or not ap:return None
    return raw,ident,ap,ip

def cancel():
    global _generation
    with _lock:
        _generation+=1
        return _generation

def signature(p):
    return p['InvocationID'],p['MainPID']

def timed_out(unit,invocation,since=None):
    # A permission failure, a deliberate pause, or a startup in progress
    # requires no restart. Read only the last transport entry for this process.
    if unit not in UNITS or len(invocation)!=32 or any(ch not in 'abcdef0123456789' for ch in invocation):
        return False
    pattern='poll' if unit==UNITS[1] else 'connection|retry|timeout'
    window='-90s' if since is None else '@%.6f'%max(since,time.time()-90)
    record=subprocess.run(['/usr/bin/journalctl','--no-pager','-b','--since='+window,
                    '-u',unit,'_SYSTEMD_INVOCATION_ID='+invocation,'--grep='+pattern,
                    '-n','1','-o','cat'],timeout=2,stderr=subprocess.DEVNULL,stdout=subprocess.PIPE,text=True)
    if record.returncode:return False
    record=record.stdout.lower()
    if any(x in record for x in ('denied','unauthorized','forbidden','recovered','registered tunnel connection')):return False
    if unit==UNITS[1]:return 'poll' in record and 'transport failed' in record and 'timed out' in record
    import re
    return bool(re.search(r'retrying connection in up to (?:[4-9]|[1-9][0-9]+)s\b',record))

def renew(unit,expected,radio,target,token):
    p=properties(unit)
    if not eligible(unit,p) or signature(p)!=expected:return False
    if time.monotonic()-_recent.get(unit,-1000.)<30:return False
    if not timed_out(unit,expected[0]) or snapshot(radio)!=target:return False
    if unit==UNITS[0] and not reserve_group(p):return False
    # The service could have recovered in the time it took to verify its unit.
    if wifi_check.run_check(0,evidence=True)[UNITS.index(unit)]!='offline':return False
    p=properties(unit)
    if not eligible(unit,p) or signature(p)!=expected or snapshot(radio)!=target:return False
    with _lock:
        now=time.monotonic()
        if token!=_generation or now-_recent.get(unit,-1000.)<30 or not allowed():return False
        _recent[unit]=now
    # No START of a stopped service. Do not replace a pending stop/isolation job.
    if token!=_generation or not allowed():return False
    subprocess.run(['/usr/bin/systemctl','--no-block','--job-mode=fail','try-restart',unit],
                   timeout=2,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return True

def candidates(previous,current):
    # Only explicit tunnel-side evidence counts. No action on a timeout in
    # our probe, an expired observation, a missing service or unknown status.
    return tuple(i for i in range(2) if previous[i]==current[i]=='offline')

JOIN_WINDOW=17
MCP_WINDOW=42  # Several 10 s polls can elapse before explicit failure is reported.

def recover(radio,selected,token):
    start=time.monotonic()
    since=time.time()
    target=None
    prior=('unknown','unknown')
    expected={}
    while token==_generation and time.monotonic()-start<MCP_WINDOW and allowed():
        current=snapshot(radio)
        if not target and time.monotonic()-start>=JOIN_WINDOW:return
        if not target and not current:
            time.sleep(.35)
            continue
        if not current or current[0]!=selected or (target and current!=target):return
        if not target:
            target=current
            for i,unit in enumerate(UNITS):
                p=properties(unit)
                if eligible(unit,p):expected[i]=signature(p)
            if not expected:return
        report=wifi_check.run_check(since,evidence=True)
        if 0 in expected:report=wifi_status.site.filter(report)
        if token!=_generation or snapshot(radio)!=target:return
        elapsed=time.monotonic()-start
        if elapsed>=MCP_WINDOW:return
        if elapsed>=JOIN_WINDOW:expected.pop(0,None)
        for i in list(expected):
            if report[i]=='ok':expected.pop(i)
        for i in candidates(prior,report):
            if i not in expected:continue
            try:
                # The old poll can fail after DHCP. Keep observing if the
                # journal has not yet confirmed a timeout on this network.
                # Only one final renewal attempt per unchanged invocation.
                if i==1:
                    if not timed_out(UNITS[i],expected[i][0],since):continue
                    if time.monotonic()-start>=MCP_WINDOW:return
                if renew(UNITS[i],expected.pop(i),radio,target,token):
                    print('Wi-Fi: reconnect requested for',('site','mcp')[i],flush=True)
            except Exception as exc:
                logging.warning('Wi-Fi: native retry for %s (%s)',('site','mcp')[i],type(exc).__name__)
        if not expected:return
        prior=report
        time.sleep(1. if elapsed<JOIN_WINDOW else 2.)

def after_join(radio,selected,token):
    def work():
        try:recover(radio,selected,token)
        except Exception as exc:
            logging.warning('Wi-Fi: native retry retained (%s)',type(exc).__name__)
    if token==_generation:
        try:threading.Thread(target=work,daemon=True,name='wifi-handover').start()
        except RuntimeError:pass

