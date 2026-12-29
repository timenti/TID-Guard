"""Offline R26 builder. Inputs: frozen development source + exact private R25 mirror."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import bundle
import transaction as tx
from freeze import check, freeze, require, file_hash, REPO, OUT, PIN

PROGRAMS='0fd7906cc96299fda95b313e650efcf671ae63ca93cc727331e8e584d1e9824a'
BASE=OUT/'TID-R25-programs.zip'
VERSION='R26.2'
SOURCE=f'TID-{VERSION}-source.zip'
UPDATE=f'TID-{VERSION}-update.zip'
DISPLAY=f'TID-{VERSION}-usr-display.zip'
PARTS={
    'guard/guard_history.py':'guard/guard_history.py',
    'panel/guard_history.py':'guard/guard_history.py',
    'guard/guard_visits.py':'guard/guard_visits.py',
    'guard/guard_monitors.py':'guard/guard_monitors.py',
    'panel/journal_ui.py':'guard/portable/ui/journal_ui.py',
    'panel/home_loop.py':'guard/portable/ui/home_loop.py',
    'panel/desk.py':'guard/portable/ui/desk.py',
    'panel/lcd_engine.py':'guard/portable/ui/lcd_engine.py',
    'panel/tid_ui.py':'guard/portable/ui/tid_ui.py',
    'panel/lcd_style.py':'guard/portable/ui/lcd_style.py',
    'panel/keyboard_ui.py':'guard/portable/ui/keyboard_ui.py',
    'panel/clockface.py':'guard/portable/ui/clockface.py',
    'panel/home25.py':'guard/portable/ui/home25.py',
    'panel/activity.py':'guard/portable/ui/activity.py',
    'panel/motion.py':'guard/portable/ui/motion.py',
    'panel/wifi_panel.py':'guard/portable/ui/wifi_panel.py',
    'panel/apps/Guard/editor.py':'guard/portable/ui/apps/Guard/editor.py',
    'panel/apps/Guard/touch_ui.py':'guard/portable/ui/apps/Guard/touch_ui.py',
    'panel/apps/Guard/controls.py':'guard/portable/ui/apps/Guard/controls.py',
    'panel/device_panel.py':'guard/portable/ui/device_panel.py',
    'panel/preferences.py':'guard/portable/ui/preferences.py',
    'panel/apps/Guard/panel.py':'guard/portable/ui/apps/Guard/panel.py',
    'panel/apps/Guests/main.py':'guard/portable/ui/apps/Guests/main.py',
    'panel/local_cards.py':'guard/portable/ui/local_cards.py',
    'panel/vpn_menu.py':'guard/portable/ui/vpn_menu.py',
    'mcp/nanokvm_observer.py':'server/nanokvm_observer.py',
    'mcp/mcp-extra.py':'server/mcp_extra.py',
    'mcp/monitor_view.py':'server/monitor_view.py',
    'mcp/nanokvm_transfer.py':'server/nanokvm_transfer.py',
    'storage/exchange_core.py':'storage/exchange_core.py',
    'storage/exchange_sd.py':'storage/exchange_sd.py',
    'storage/exchange_sd_broker.py':'storage/exchange_sd_broker.py',
    'storage/exchange_s3.py':'storage/exchange_s3.py',
}

def render_transfer(previous, source):
    """Keep the pinned USB profile, job lifecycle and listener exactly as shipped."""
    begin, end = b'\ndef issue(args):\n', b'\ndef assemble(args):\n'
    for data in (previous, source):
        require(data.count(begin)==data.count(end)==1 and data.index(begin)<data.index(end),
                'unexpected transfer layout')
    return previous[:previous.index(begin)] + source[source.index(begin):source.index(end)] + previous[previous.index(end):]

def render_monitor(previous, source):
    # Recover only the trusted installation constants from the pinned input.
    subnet,=re.findall(rb'ipaddress\.IPv4Network\("([0-9./]+)"\)',previous)
    peer,=re.findall(rb'pwd\.getpwnam\("([a-z0-9-]+)"\)',previous)
    network=ipaddress.IPv4Network(subnet.decode('ascii'))
    require(network.prefixlen==24 and any(network.subnet_of(ipaddress.IPv4Network(n))
        for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')),'legacy profile')
    for key,value in ((b'LEGACY_USB_CIDR = None',b'LEGACY_USB_CIDR = "'+subnet+b'"'),
                      (b'MONITOR_PEER = "tid-guard"',b'MONITOR_PEER = "'+peer+b'"')):
        require(source.count(key)==1,'profile placeholder')
        source=source.replace(key,value)
    return source

def unpack(base, root):
    require(file_hash(base)==PROGRAMS,'unexpected base archive')
    check(base)
    with zipfile.ZipFile(base) as archive:
        archive.extractall(root)
    require(file_hash(root/'board.json')==PIN,'unexpected inventory')
    return json.loads((root/'board.json').read_bytes())

def display_candidate(src,out):
    """Offline only. The transactional updater must not replace the physical switch."""
    with zipfile.ZipFile(src) as old,zipfile.ZipFile(out,'w') as new:
        require(sorted(old.namelist())==['__main__.py','isolation.py','usr_agent.py','usr_io.py'],'USR layout')
        for key in old.namelist():
            value=old.read(key)
            if key in ('usr_io.py','usr_agent.py'):
                modified=(REPO/'guard/panel'/key).read_bytes()
                before,after=(
                    (b'self.next=now+max(1/24,(time.monotonic()-now)*6)',
                     b'from lcd_engine import frame_delay\n        self.next=now+frame_delay(time.monotonic()-now,False)')
                    if key=='usr_io.py' else
                    (b'time.sleep(.018 if self.mode',b'time.sleep(max(.001,min(.06,self.screen.next-time.monotonic())) if self.mode'))
                require(value.count(before)==1 and value.replace(before,after)==modified,'unexpected USR change '+key)
                value=modified
            compile(value,key,'exec')
            new.writestr(zipfile.ZipInfo(key),value)

def build(base, out):
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        data=unpack(base,root)
        target=root/'matched'
        for key,source in PARTS.items():
            dest=target/key
            require(file_hash(dest)==data['files'][key][0],key)
            path=REPO/source
            require(path.resolve()==path and path.is_file(),source)
            raw=path.read_bytes()
            if key=='guard/guard_monitors.py':
                raw=render_monitor(dest.read_bytes(),raw)
            elif key=='mcp/nanokvm_transfer.py':
                raw=render_transfer(dest.read_bytes(),raw)
            dest.write_bytes(raw)
        bundle.pack(out/UPDATE,root/'board.json',target,VERSION)
        display_candidate(target/'usr/switch.zip',out/DISPLAY)
        with zipfile.ZipFile(out/UPDATE) as archive:
            plan=tx.inspect(archive)
        require(plan['base']==data and set(plan['targets'])==set(PARTS),'incorrect changes')
        services={s for key in PARTS for s in tx.GROUPS[key.partition('/')[0]]}
        require(all(data['units'].get(s+'.service')=='active' for s in services),'unexpected service state')
        summary=dict(version=VERSION,stage='offline candidate',inventory=PIN,baseline=PROGRAMS,
                     artifact=file_hash(out/UPDATE),services=sorted(services),
                     separate_display_only=dict(file=DISPLAY,sha256=file_hash(out/DISPLAY),bundled=False),
                     changes={k:dict(source=PARTS[k],before=data['files'][k][0],after=h)
                              for k,h in plan['targets'].items()})
        raw=json.dumps(summary,indent=2,sort_keys=True).encode()+b'\n'
        dest=out/'manifest.json'
        if dest.exists():require(dest.read_bytes()==raw,'manifest conflict')
        else:dest.write_bytes(raw)

if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--base',type=Path,default=BASE)
    args.add_argument('--out',type=Path,required=True)
    args.add_argument('--snapshot',action='store_true',help='Only from original source checkout')
    opts=args.parse_args()
    output=opts.out.resolve()
    output.mkdir(parents=True,exist_ok=True)
    if opts.snapshot:freeze(output,VERSION)
    build(opts.base.resolve(),output)
