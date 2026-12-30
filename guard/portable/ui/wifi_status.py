"""Only while the normal Wi-Fi menu is open. No user/SSID data in the worker."""
import threading,time
from pathlib import Path
import ipaddress,sys
from wifi_link import permitted,MARK
from wifi_check import run_check,EMPTY,ERROR
from tid_ui import label,WHITE,MUTED,RED
from tid_ui import LINK as DISPLAY
def valid_host(ip,table=None):
    try:
        addr=ipaddress.IPv4Address(ip)
        if addr.is_unspecified or addr.is_reserved or addr.is_multicast or addr.is_loopback or addr.is_link_local:return False
        if table is None:table=Path('/proc/net/route').read_text()
        for row in table.splitlines():
            cols=row.split()
            if len(cols)<8 or cols[0]!='wlan0' or cols[7]=='00000000' or int(cols[3],16)&3!=1:continue
            base,mask=(int.from_bytes(bytes.fromhex(cols[ix]),sys.byteorder) for ix in (1,7))
            if int(addr)&mask!=base:continue
            net=ipaddress.IPv4Network((base,str(ipaddress.IPv4Address(mask))))
            return net.prefixlen>=31 or addr not in (net.network_address,net.broadcast_address)
    except (ValueError,TypeError,OSError):pass
    return False

def compact(d,ui,y,values):
    if values==EMPTY:
        label(d,ui.face,42,y,'Проверка связи' + dots(),179,15,False,'#e1e1e5')
        return
    for x,text,state in zip((42,151),('Сайт KVM','MCP'),values):
        color=DISPLAY[state][1]
        if state=='wait':
            label(d,ui.face,x,y,text+dots(),104 if x==42 else 72,15,False,WHITE)
        else:
            from tid_ui import status_dot
            status_dot(d,ui.face,x,y,text,15,color)
            label(d,ui.face,x+13,y,text,90,15,False,'#c5c5ca')

def dots():
    return '.'*(1+int(time.monotonic()*2)%3)

def indicators(d,ui,values):
    d.line((160,49,160,76),fill='#37373a')
    for x,title,state in zip((81,239),('Сайт KVM','Канал MCP'),values):
        msg,tone=DISPLAY[state]
        label(d,ui.face,x,53,title,144,16,True,WHITE,'m')
        if state=='wait':
            label(d,ui.face,x-51,72,'Проверка'+dots(),119,16,False,'#e1e1e5')
        else:label(d,ui.face,x,72,msg,144,16,False,tone,'m')


# A ready response alone can describe the old socket after wlan0 was moved.
# Keep the boundary across menu reopenings. No address or network name retained.
class Registration:
    def __init__(self):
        self.lock=threading.Lock()
        self.pending=0
    def changed(self,started):
        with self.lock:
            self.pending=max(self.pending,started)
    def filter(self,states):
        if states[0]!='ok':return states
        with self.lock:cut=self.pending
        if not cut:return states
        if registered_since(cut):
            with self.lock:
                if self.pending==cut:self.pending=0
                if not self.pending:return states
        # A local 200 without a fresh registration is inconclusive, never
        # evidence of a fault and never a reason to stop or restart a service.
        return ('wait' if time.monotonic_ns()//1000-cut<30_000_000 else 'unknown',states[1])

site=Registration()

def registered_since(cut):
    import subprocess
    try:
        from wifi_reconnect import properties,UNITS
        unit=UNITS[0]
        p=properties(unit)
        ident=p.get('InvocationID','')
        if (p.get('Id')!=unit or p.get('ActiveState')!='active' or len(ident)!=32
                or any(c not in 'abcdef0123456789' for c in ident)):return False
        # On the appliance (systemd 249), combining -n 1 with --grep
        # can lose a real registration. Read the newest matching record
        # in reverse order, bounding both its size and the time we wait.
        cmd=['/usr/bin/journalctl','--no-pager','-b','-u',unit,
             '_SYSTEMD_INVOCATION_ID='+ident,'--grep=Registered tunnel connection',
             '-r','-o','json','--output-fields=_SYSTEMD_INVOCATION_ID,MESSAGE']
        event=_first_registration(cmd)
        return (event.get('_SYSTEMD_INVOCATION_ID')==ident
                and 'Registered tunnel connection' in event.get('MESSAGE','')
                and cut<int(event['__MONOTONIC_TIMESTAMP'])<=time.monotonic_ns()//1000)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError):
        return False

def _first_registration(cmd):
    import json,os,select,subprocess
    end=time.monotonic()+1.5
    buf=bytearray()
    with subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            while len(buf)<16384:
                remaining=end-time.monotonic()
                if remaining<=0 or not select.select([proc.stdout],[],[],remaining)[0]:break
                part=os.read(proc.stdout.fileno(),min(4096,16384-len(buf)))
                if not part:break
                buf.extend(part)
                if b'\n' in part:
                    if proc.poll() not in (0,None):break
                    return json.loads(buf.partition(b'\n')[0])
            return {}
        finally:
            if proc.poll() is None:proc.kill()

class Settling:
    """A positive reading completes its own channel immediately. Initial
    failures must outlast the handover window and a second observation."""
    def __init__(self,now):
        self.started=now
        self.failures=[0,0]
        self.seen=[False,False]
    def update(self,states,now):
        out=[]
        for i,state in enumerate(states):
            if state=='ok':
                self.seen[i]=True
                self.failures[i]=0
            elif state in ('no','wait'):
                self.failures[i]+=1
                pending=(not self.seen[i] and now-self.started<30) or self.failures[i]<2
                state='wait' if pending else 'no'
            else:
                self.failures[i]=0
            out.append(state)
        return tuple(out)

class Live:
    def __init__(self,wifi):
        self.wifi=wifi
        self.closed=threading.Event()
        self.generation=0
        self.result=None
        self.thread=threading.Thread(target=self.worker,daemon=True)
    def invalidate(self):
        self.generation+=1
        self.result=None
    def values(self,raw):
        result=self.result
        if not result:return EMPTY
        seq,name,stamp,values=result
        if seq!=self.generation or name!=raw or time.monotonic()-stamp>15:return EMPTY
        return values
    def repaint(self,raw):
        values=self.values(raw)
        return (values,int(time.monotonic()*2) if 'wait' in values else 0)
    def snapshot(self):
        if self.closed.is_set() or not permitted() or MARK.exists():return None
        name,s=self.wifi.current()
        if not name:return None
        return self.generation,name,s.get(b'id'),s.get(b'bssid'),s.get(b'ip_address',b'').decode('ascii','ignore')
    def worker(self):
        last=None
        due=0.
        since=time.time()
        while not self.closed.is_set():
            try:
                current=self.snapshot()
                if current!=last:
                    last=current
                    self.result=None
                    due=0.
                    since=time.time()
                    settling=Settling(time.monotonic())
                if current and time.monotonic()>=due:
                    if not valid_host(current[-1]):
                        data=('no','no')
                    else:
                        data=site.filter(run_check(since))
                    if self.snapshot()==current:
                        data=settling.update(data,time.monotonic())
                        self.result=(current[0],current[1],time.monotonic(),data)
                        due=time.monotonic()+(1.6 if 'wait' in data else 3.2 if 'no' in data else 8)
                    else:
                        self.result=None
                        last=None
                elif not current:self.result=None
            except Exception:
                self.result=(last[0],last[1],time.monotonic(),ERROR) if last else None
                due=time.monotonic()+4
            self.closed.wait(.8)
