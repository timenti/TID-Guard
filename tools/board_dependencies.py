"""Verify pinned, unconfigured dependencies for an offline NanoKVM release."""
import ast
import hashlib
from pathlib import Path
import re
import sys
import zipfile

if __package__:
    from . import bundle
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import bundle


def digests(data):
    vpn={}
    for line in data['guard/portable/runtime.sha256'].decode('ascii').splitlines():
        h,k=line.split('  ')
        if k in vpn or not re.fullmatch('[0-9a-f]{64}',h):
            raise ValueError('Bad VPN checksum table')
        vpn[k]=h
    if set(vpn)!={'sing-box','libcronet.so'}:
        raise ValueError('Expected two ARM64 dependencies')
    # Resolve the same exact installer files as the Windows client. Never download here.
    storage=ast.parse(data['storage/exchange_windows.py'])
    deps,=[ast.literal_eval(node.value) for node in storage.body if isinstance(node,ast.Assign)
           and isinstance(node.value,ast.Dict) and {getattr(k,'value',None) for k in node.value.keys}=={'winfsp','rclone'}]
    pins={'guard/lib/'+k:v for k,v in vpn.items()}
    for key,ext in [('winfsp','msi'),('rclone','zip')]:
        spec=deps[key]
        name=spec['url'].rsplit('/',1)[1]
        if (not re.fullmatch(key+r'-[a-z0-9.-]+\.'+ext,name) or
                not re.fullmatch('[0-9a-f]{64}',spec['sha256']) or name.encode() not in data['windows/TIDHost.cs']):
            raise ValueError('Unexpected Windows dependency')
        pins['windows/deps/'+name]=spec['sha256']
    webview=dict(re.findall(r"^\s*'((?:Microsoft\.Web\.WebView2\.(?:Core|WinForms)|WebView2Loader)\.dll|LICENSE\.txt|NOTICE\.txt)'='([A-F0-9]{64})'",
                            data['windows/Remote-Drive.ps1'].decode('utf-8-sig'),re.M))
    if len(webview)!=5:
        raise ValueError('Missing WebView2 dependency or notice')
    pins.update({'windows/deps/'+k:v.lower() for k,v in webview.items()})
    return pins


def build(inputs,target):
    data=bundle.sources()
    pins=digests(data)
    files={}
    for key,want in pins.items():
        p=inputs/Path(key).name
        if p.resolve()!=p.absolute() or not p.is_file() or p.stat().st_size>100*1024**2:
            raise ValueError('Missing or indirect dependency '+key)
        content=p.read_bytes()
        if hashlib.sha256(content).hexdigest()!=want:
            raise ValueError('Checksum mismatch '+key)
        if key.startswith('guard/') and (content[:6]!=b'\x7fELF\x02\x01' or content[18:20]!=b'\xb7\x00'):
            raise ValueError('Wrong VPN architecture')
        files[key]=content
    files['guard/lib/LICENSE']=data['guard/portable/LICENSE']
    files['SHA256SUMS']=bundle.sums(files)
    bundle.windows_zip(target,files)
    with zipfile.ZipFile(target) as z:
        if sorted(z.namelist())!=sorted(files) or any(z.read(n)!=v for n,v in files.items()):
            raise ValueError('Dependency archive readback failed')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs',type=Path)
    parser.add_argument('out',type=Path)
    args=parser.parse_args()
    build(args.inputs,args.out)
    print('Verified ARM64 dependencies, Windows installers and WebView2 resources')
