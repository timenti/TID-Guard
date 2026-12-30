"""Create the release inputs from published, signature-verified predecessor ZIPs."""
from pathlib import Path
import argparse,json,sys
HERE=Path(__file__).resolve().parent/'maintenance'
sys.path.insert(0,str(HERE))
import release_shared as r
from release_public import PUBLIC

def prepare(target,base,earlier,public=PUBLIC):
    def trusted(path):
        return r.signed_manifest(path.read_bytes(),path.with_suffix(path.suffix+'.sig').read_bytes(),public)
    stable=trusted(base)
    r.require(not r.is_beta(stable['build']) and r.version(stable['build'])<r.version(target),'stable base')
    sources={}
    for path in earlier:
        m=trusted(path)
        key=m['build']
        r.require(key not in sources and key!=stable['build'],'duplicate predecessor')
        sources[key]=r.digest(r.encode(m['after']))
    r.compatible_bases(target,sources)
    return stable['after'],dict(target=target,sources=sources)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('target')
    parser.add_argument('stable',type=Path)
    parser.add_argument('earlier',nargs='*',type=Path)
    args=parser.parse_args()
    base,extra=prepare(args.target,args.stable,args.earlier)
    for name,value in [('release_base',base),('release_compatible',extra)]:
        (HERE/(name+'.json')).write_text(json.dumps(value,indent=2,sort_keys=True)+'\n','utf8')
