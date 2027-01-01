"""Assemble a local candidate. Never edit installed or working-tree R24 files."""
from pathlib import Path
import sys,hashlib,shutil,json
HERE=Path(__file__).resolve().parent
GUARD=HERE.parent
if __package__:
    from .guard_delta import replace_once,overlay
else:
    from guard_delta import replace_once,overlay

def assemble(guard=GUARD):
    """Use the same panel and web hooks for the offline preview and release."""
    here=guard/'portable'
    files={}
    # The panel is built directly from source, never by rewriting R24 functions.
    # Require explicit reconciliation if the stable branch advances.
    pinned=json.loads((here/'ui_base.json').read_text('utf8'))
    ui=here/'ui'
    for source in sorted(ui.rglob('*.py')):
        path='panel/'+source.relative_to(ui).as_posix()
        before=(guard/path).read_bytes() if (guard/path).exists() else None
        if pinned.get(path)!=(hashlib.sha256(before).hexdigest() if before else None):
            raise ValueError('review changed panel base '+path)
        code=source.read_bytes()
        compile(code,str(source),'exec')
        files[path]=before,code
    if set(pinned)-files.keys():raise ValueError('missing panel source')
    for path in ('guard_gateway.py','web/assets/desktop-DDd5J7BG.js'):
        data=(guard/path).read_bytes()
        files[path]=data,overlay(Path(path).name,data.decode('utf8')).encode()
    for target in ['panel/menu25.png','panel/material-refresh.png','panel/material-license.txt','vpn_guard.py','web/assets/tid-vpn.js']:
        p=here/Path(target).name
        files[target]=None,p.read_bytes()
    for name in ('broker.py','latency.py','panel_ping.py','transport.py','portable.py','subscriptions.py','formats.py','route_rank.py','tid-portable.service.in'):
        files['lib/'+name]=None,(here/name).read_bytes()
    files['lib/wifi_check.py']=None,(guard/'panel/wifi_check.py').read_bytes()
    # Share the exact existing fresh-registration check without importing panel UI in a service.
    registration=(ui/'wifi_status.py').read_text('utf8')
    fn=registration[registration.index('def registered_since('):registration.index('class Settling:')]
    recon=(guard/'panel/wifi_reconnect.py').read_text('utf8')
    fn=replace_once(fn,'        from wifi_reconnect import properties,UNITS','')
    files['lib/registration.py']=None,('import time,subprocess\n'+recon[recon.index('UNITS='):recon.index('_lock=')]+
        recon[recon.index('def properties'):recon.index('def eligible')]+fn).encode()
    for name in ('net_scope.py','catalogue.py'):
        for prefix in ('panel/','lib/'):files[prefix+name]=None,(here/name).read_bytes()
    # Read-only adapter for the same supplicant as the panel. Do not copy management operations.
    wifi=files['panel/wifi_link.py'][1].decode('utf8')
    reader=wifi[:wifi.index('def strength(')]+wifi[wifi.index('class Wifi:'):wifi.index('    def ok(self,')]+wifi[wifi.index('    def state(self):'):wifi.index('    def signal(self):')]+wifi[wifi.index('    def profiles(self):'):wifi.index('    def auto(self,')]
    # No panel authority in the VPN reader.
    reader=replace_once(reader,'def _usr_permitted():','def permitted():')
    reader=replace_once(reader,"dir='/run'","dir='/run/tid-portable'")
    reader=replace_once(reader,"    def ask(self,command):","    def ask(self,command):\n        if command not in (b'STATUS',b'LIST_NETWORKS'):raise Unavailable()")
    files['lib/radio.py']=None,reader.encode()
    for mode in ('on','off'):
        name='tid-wifi-'+mode+'.service'
        files['units/'+name]=None,(here/'units'/name).read_bytes()
    return files

def build(out):
    files=assemble()
    target=out/'candidate'
    (target/'panel/art').mkdir(parents=True,exist_ok=True)
    for sprite in (GUARD/'panel/art').glob('*.png'):
        shutil.copyfile(sprite,target/'panel/art'/sprite.name)
    records={}
    for name,(before,after) in files.items():
        dest=target/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(after)
        if before:
            src=out/'baseline'/name
            src.parent.mkdir(parents=True,exist_ok=True)
            if src.exists() and src.read_bytes()!=before:raise ValueError('local baseline changed')
            src.write_bytes(before)
        records[name]=[hashlib.sha256(v).hexdigest() if v else None for v in (before,after)]
    (target/'hashes.json').write_text(json.dumps(records,indent=2,sort_keys=True))
    return target
if __name__=='__main__':print(build(Path(sys.argv[1])))

