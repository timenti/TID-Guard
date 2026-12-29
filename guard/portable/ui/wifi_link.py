"""Local-only NanoKVM Pro WLAN client. Use the existing supplicant socket.
All names are bytes until rendered. No shell, argv, logs or separate password store.
"""
from pathlib import Path
import os,hashlib,time,signal,socket,tempfile,subprocess,re,ipaddress
from dataclasses import dataclass

SOCK=Path('/run/wpa_supplicant/wlan0')
AUTO=Path('/etc/kvm/wifi.conf')
MARK=Path('/run/tid-panel-disconnected')
DHCP='/kvmcomm/scripts/udhcpc.script'
class Unavailable(OSError):pass

def permitted():
    return (Path('/run/tid-usr/permit').is_file() and
            Path('/var/lib/tid-usr/isolation').read_bytes()==b'local-open-v1\n')

def decode(s):
    def sub(m):
        c=m[1]
        if c.startswith(b'x'):return bytes.fromhex(c[1:].decode('ascii'))
        return {b'n':b'\n',b't':b'\t',b'r':b'\r',b'e':b'\x1b'}.get(c,c)
    return re.sub(rb'\\(x[0-9a-fA-F]{2}|[\\nter"])',sub,s)

def valid(ssid):
    try:return 0<len(ssid)<=32 and ssid.decode().isprintable() and bool(ssid.strip())
    except UnicodeError:return False

def strength(db):return 3 if db>=-58 else 2 if db>=-71 else 1

@dataclass(frozen=True)
class Network:
    raw:bytes
    level:int
    security:str
    active:bool=False
    @property
    def name(self):return self.raw.decode('utf8','replace')

def inventory(rows,active=b'',signal=-70,secure=True):
    nets={}
    for line in rows.split(b'\n'):
        fields=line.split(b'\t',4)
        if len(fields)!=5:continue
        mac,band,rssi,flags,name=fields
        raw=decode(name)
        if not valid(raw) or not re.fullmatch(rb'-?\d{1,3}',rssi) or b'[ESS]' not in flags:continue
        if b'SAE' in flags:kind='WPA3'
        elif b'WPA2-PSK' in flags or b'RSN-PSK' in flags:kind='WPA2'
        elif flags==b'[ESS]' or flags==b'[WPS][ESS]':kind='Открытая'
        else:kind='Другая'
        level=strength(int(rssi))
        if raw in nets:
            prev=nets[raw]
            if prev.security!=kind:
                if {prev.security,kind}=={'WPA2','WPA3'}:kind='WPA3'
                else:kind='Другая'
            level=max(level,prev.level)
        nets[raw]=Network(raw,level,kind,raw==active)
    if active and valid(active):
        kind=nets[active].security if active in nets else ('Защищена' if secure else 'Открытая')
        nets[active]=Network(active,strength(signal),kind,True)
    return sorted(nets.values(),key=lambda n:(not n.active,-n.level,n.name.casefold()))

def legacy_name(raw):
    # The vendor field is unquoted. Never serialize shell metacharacters.
    return valid(raw) and all(c.isalnum() or c in ' ._:-' for c in raw.decode())

def atomic(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as t:
        t.write(value);t.flush();os.fsync(t.fileno())
    os.replace(t.name,path)

def dhcp_pid():
    for path in Path('/proc').glob('[0-9]*/cmdline'):
        try:args=path.read_bytes().strip(b'\0').split(b'\0')
        except OSError:continue
        if (os.path.basename(args[0])==b'udhcpc' and args[1:]==[b'-i',b'wlan0',b'-s',os.fsencode(DHCP)]):
            return int(path.parent.name)
    return None

def lease(release=False):
    if not permitted():raise Unavailable()
    pid=dhcp_pid()
    if pid:
        os.kill(pid,signal.SIGUSR2 if release else signal.SIGUSR1)
    elif not release:
        # Fixed, noninteractive DHCP client. No access to other network names or user input.
        run(['/usr/bin/systemd-run','--collect','--unit=tid-wlan-lease','-p','NoNewPrivileges=yes',
             '-p','Type=forking','/usr/sbin/udhcpc','-i','wlan0','-s',DHCP],12)

def run(cmd,limit):
    if not permitted():raise Unavailable()
    try:subprocess.run(cmd,check=True,timeout=limit,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except subprocess.SubprocessError:raise Unavailable() from None

# These are the only firmware operations available from the local switch.
# Never run wifi.sh in the AF_UNIX-only LCD service or on opening a page.
VENDOR=Path('/kvmcomm/scripts/wifi.sh')
VENDOR_SHA='19e05897e44890a181d8644f358ee383e7bd15338c9931a74b8995ac4e8cf1ce'
RADIOS=Path('/sys/class/net')
IP='/usr/bin/ip'
AP=Path('/run/hostapd/wlan0')
CONTROL='/usr/bin/systemctl'
class AccessPointBusy(Unavailable):pass

def check_station():
    if not permitted() or sorted(p.name for p in RADIOS.glob('wlan*'))!=['wlan0']:
        raise Unavailable()
    if AP.is_socket():raise AccessPointBusy()

def interface_up():
    # IFF_UP is the administrative bit, independent of association and DHCP.
    flags=(RADIOS/'wlan0'/'flags').read_bytes().strip()
    if not re.fullmatch(rb'0x[0-9a-fA-F]{1,8}',flags):raise Unavailable()
    return bool(int(flags,16)&1)

def set_interface(on):
    check_station()
    if interface_up()!=on:
        run([IP,'link','set','dev','wlan0','up' if on else 'down'],2)
    if not permitted() or interface_up()!=on:raise Unavailable()

def native_switch(mode):
    """Runs only in the two fixed units. No SSID or secret arguments."""
    import stat
    if mode not in ('on','off'):raise Unavailable()
    check_station()
    meta=VENDOR.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid or meta.st_mode&0o022 or
        not meta.st_mode&0o100 or meta.st_size>131072 or
        hashlib.sha256(VENDOR.read_bytes()).hexdigest()!=VENDOR_SHA):
        raise Unavailable()
    radio=Wifi()
    if mode=='off':
        saved=radio.before_disconnect() if SOCK.is_socket() else b'1'
        check_station()
        run([str(VENDOR),'connect_stop'],12)
        if AUTO.exists():raise Unavailable()
        set_interface(False)
        # A driver or another manager can bring the station back up.
        time.sleep(.25)
        if not permitted() or not radio.disconnected():raise Unavailable()
        atomic(MARK,saved)
    else:
        was_up=interface_up()
        try:
            set_interface(True)
            run([str(VENDOR),'try_scan'],12)
            check_station()
            radio.ready()
        except OSError:
            # Only undo the transition we made. Never drop an existing link.
            if not was_up and permitted() and not AP.is_socket():
                set_interface(False)
            raise

def station_state(state):
    value=state.get(b'wpa_state')
    if value not in (b'DISCONNECTED',b'INTERFACE_DISABLED',b'INACTIVE',b'SCANNING',
                     b'AUTHENTICATING',b'ASSOCIATING',b'ASSOCIATED',b'4WAY_HANDSHAKE',
                     b'GROUP_HANDSHAKE',b'COMPLETED'):raise Unavailable()
    return value

class Wifi:
    def ask(self,command):
        if not permitted():raise Unavailable()
        with tempfile.TemporaryDirectory(dir='/run') as d,socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
            sock.settimeout(.22)
            sock.bind(str(Path(d)/'q'))
            sock.connect(str(SOCK))
            sock.send(command)
            answer=sock.recv(65536).rstrip(b'\n')
        if not answer or answer.startswith((b'FAIL',b'UNKNOWN')):raise Unavailable()
        return answer
    def ok(self,command):
        if self.ask(command)!=b'OK':raise Unavailable()
    def state(self):
        return dict(x.split(b'=',1) for x in self.ask(b'STATUS').split(b'\n') if b'=' in x)
    def current(self):
        state=self.state()
        active=decode(state.get(b'ssid',b'')) if state.get(b'wpa_state')==b'COMPLETED' else b''
        return active,state
    def signal(self):
        try:return int(dict(x.split(b'=',1) for x in self.ask(b'SIGNAL_POLL').split(b'\n') if b'=' in x)[b'RSSI'])
        except (OSError,ValueError,KeyError):return -70
    def enabled(self):
        if not permitted():raise Unavailable()
        if not interface_up() or not SOCK.is_socket() or AP.is_socket():return False
        if station_state(self.state())==b'INTERFACE_DISABLED':return False
        # A native station start supersedes the prior runtime marker.
        if MARK.exists() and permitted():MARK.unlink(missing_ok=True)
        return True
    def ready(self):
        if not interface_up() or not SOCK.is_socket() or self.ask(b'PING')!=b'PONG':raise Unavailable()
        if station_state(self.state())==b'INTERFACE_DISABLED':raise Unavailable()
        return self.profiles()
    def disconnected(self):
        if interface_up() or AUTO.exists():return False
        if not SOCK.is_socket():return True
        state=self.state()
        return (station_state(state) in (b'DISCONNECTED',b'INACTIVE',b'INTERFACE_DISABLED') and
                not state.get(b'ip_address'))
    def before_disconnect(self):
        raw,state=self.current()
        station_state(state)
        i=state.get(b'id',b'')
        profiles=self.profiles()
        if not raw or not self.auto(raw) or profiles.get(i)!=(raw,True):return b'1'
        return b'auto '+i+b' '+hashlib.sha256(raw).hexdigest().encode()
    def home(self):
        try:
            if AP.is_socket():return 'Точка доступа',0
            if not self.enabled():return 'Выключен',-1
            raw,state=self.current()
            if raw:return (raw.decode('utf8','replace'),strength(self.signal()))
            return ('Нет сети',0)
        except OSError:return ('Нет ответа',0)
    def scan(self):
        if not self.enabled():return []
        try:self.ok(b'SCAN')
        except Unavailable:pass # A scan may already be in progress.
        return self.results()
    def results(self):
        raw,state=self.current()
        return inventory(self.ask(b'SCAN_RESULTS'),raw,self.signal() if raw else -70,state.get(b'key_mgmt')!=b'NONE')
    def profiles(self):
        rows={}
        for line in self.ask(b'LIST_NETWORKS').split(b'\n'):
            cols=line.split(b'\t')
            if len(cols)==4 and cols[0].isdigit():rows[cols[0]]=(decode(cols[1]),b'DISABLED' not in cols[3])
        return rows
    def auto(self,raw):
        return AUTO.is_file() and AUTO.read_bytes().rstrip(b'\n')==b'WIFI_CFG_SSID='+raw
    def pin(self,raw):
        if not permitted() or (raw and not legacy_name(raw)):raise Unavailable()
        atomic(AUTO,b'WIFI_CFG_SSID='+raw+b'\n' if raw else b'')
    def power(self,on):
        if type(on) is not bool:raise Unavailable()
        check_station()
        if not on:
            run([CONTROL,'--job-mode=fail','start','tid-wifi-off.service'],23)
            if not permitted() or not MARK.is_file() or not self.disconnected():raise Unavailable()
            return
        run([CONTROL,'--job-mode=fail','reload-or-restart','tid-wifi-on.service'],23)
        check_station()
        profiles=self.ready()
        saved=MARK.read_bytes() if MARK.is_file() else b''
        # Only restore the exact profile previously pinned by this switch.
        # Never try_previous_wifi, reset, choose an arbitrary SSID or use an AP.
        raw,state=self.current()
        if not raw:
            for i,(name,_) in profiles.items():
                if saved!=b'auto '+i+b' '+hashlib.sha256(name).hexdigest().encode():continue
                if not legacy_name(name):raise Unavailable()
                self.ok(b'ENABLE_NETWORK '+i)
                self.ok(b'SAVE_CONFIG')
                self.pin(name)
                break
            self.ok(b'RECONNECT')
        if not permitted():raise Unavailable()
        MARK.unlink(missing_ok=True)
        if (not state.get(b'ip_address') and
                (raw or AUTO.is_file() or any(flag for _,flag in profiles.values()))):lease()
    def identify(self,raw):
        current,state=self.current()
        i=state.get(b'id',b'')
        if current!=raw or self.profiles().get(i,(None,))[0]!=raw:raise Unavailable()
        return i,state
    def forget(self,raw):
        i,_=self.identify(raw)
        pinned=self.auto(raw)
        if pinned:self.pin(b'')
        try:
            self.ok(b'REMOVE_NETWORK '+i)
            self.ok(b'SAVE_CONFIG')
        except OSError:
            self.ok(b'RECONFIGURE')
            if pinned:self.pin(raw)
            raise
        lease(True)
    def wait(self,i,seconds=13,ip=False):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            s=self.state()
            if s.get(b'wpa_state')==b'COMPLETED' and s.get(b'id')==i:
                if not ip:return True
                try:
                    addr=ipaddress.IPv4Address(s.get(b'ip_address',b'').decode())
                    if not (addr.is_link_local or addr.is_unspecified):return True
                except ValueError:pass
            time.sleep(.22)
        return False
    def join(self,net,password):
        if not valid(net.raw) or net.security not in ('WPA2','WPA3','Открытая'):raise Unavailable()
        if MARK.exists() or not permitted():raise Unavailable()
        old=self.state().get(b'id',b'')
        profiles=self.profiles()
        matches=[i for i,(name,_) in profiles.items() if name==net.raw]
        if len(matches)>1:raise Unavailable()
        # A saved protected profile may never silently downgrade to an open AP.
        if matches and net.security=='Открытая' and self.ask(b'GET_NETWORK '+matches[0]+b' key_mgmt')!=b'NONE':
            raise Unavailable()
        if net.security=='Открытая' and password:raise ValueError()
        if password is not None and net.security!='Открытая' and not 8<=len(password.encode())<=63:raise ValueError()
        reuse=bool(matches and password is None)
        if not reuse and password is None and net.security!='Открытая':raise ValueError()
        prior_pin=AUTO.read_bytes() if AUTO.exists() else b''
        i=matches[0] if reuse else self.ask(b'ADD_NETWORK')
        if not i.isdigit():raise Unavailable()
        switched=removed=pinned=False
        try:
            if not reuse:
                def field(k,v):self.ok(b'SET_NETWORK '+i+b' '+k+b' '+v)
                field(b'ssid',net.raw.hex().encode())
                if net.security=='WPA2':
                    field(b'key_mgmt',b'WPA-PSK')
                    field(b'psk',hashlib.pbkdf2_hmac('sha1',password.encode(),net.raw,4096,32).hex().encode())
                elif net.security=='WPA3':
                    field(b'key_mgmt',b'SAE')
                    field(b'sae_password',password.encode().hex().encode())
                    field(b'ieee80211w',b'2')
                else:field(b'key_mgmt',b'NONE')
                password=None
            switched=True;lease(True)
            self.ok(b'SELECT_NETWORK '+i)
            if not self.wait(i):raise Unavailable()
            lease()
            if not self.wait(i,10,True) or self.current()[0]!=net.raw:raise Unavailable()
            self.pin(net.raw if legacy_name(net.raw) else b'')
            pinned=True
            if not reuse and matches:
                self.ok(b'REMOVE_NETWORK '+matches[0])
                removed=True
            self.ok(b'SAVE_CONFIG')
        except BaseException:
            if permitted():
                if pinned:atomic(AUTO,prior_pin)
                if removed:
                    self.ok(b'RECONFIGURE')
                    if old in profiles:
                        name=profiles[old][0]
                        ids=[key for key,(ssid,_) in self.profiles().items() if ssid==name]
                        if len(ids)==1:
                            self.ok(b'SELECT_NETWORK '+ids[0])
                            if self.wait(ids[0],10):lease()
                    raise
                if not reuse:
                    try:self.ok(b'REMOVE_NETWORK '+i)
                    except OSError:pass
                if switched:
                    if old in profiles:
                        self.ok(b'SELECT_NETWORK '+old)
                        if self.wait(old,10):lease()
                    else:
                        for j,(_,enabled) in profiles.items():
                            if enabled:self.ok(b'ENABLE_NETWORK '+j)
            raise

if __name__=='__main__':
    import sys
    try:
        if len(sys.argv)!=2:raise Unavailable()
        native_switch(sys.argv[1])
    except (OSError,ValueError):
        raise SystemExit(1) from None

