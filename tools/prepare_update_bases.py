"""Create the release inputs from published, signature-verified predecessor ZIPs."""
from pathlib import Path
import argparse,json,sys
HERE=Path(__file__).resolve().parent/'maintenance'
sys.path[:0]=[str(HERE),str(HERE.parents[1])]
import release_shared as r
from release_public import PUBLIC

def prepare(target,base,earlier,public=PUBLIC,*,introduced=()):
    def trusted(path):
        return r.signed_manifest(path.read_bytes(),path.with_suffix(path.suffix+'.sig').read_bytes(),public)
    stable=trusted(base)
    r.require(not r.is_beta(stable['build']) and r.version(stable['build'])<r.version(target),'stable base')
    full=set(stable['after'])|set(introduced)
    r.require(r.scope(full),'unsupported target programs')
    sources={}
    for path in earlier:
        m=trusted(path)
        key=m['build']
        r.require(key not in sources and key!=stable['build'],'duplicate predecessor')
        # A newly managed file must still have its initial reviewed contents.
        # Neither remove targets from a predecessor nor mix releases.
        r.require(set(stable['after'])<=set(m['after'])<=full,'predecessor scope')
        additions={k:r.DEFAULTS[k] for k in full-set(m['after'])}
        sources[key]=r.digest(r.encode({**m['after'],**additions}))
    r.compatible_bases(target,sources)
    return stable['after'],dict(target=target,sources=sources)

def extensions(before,previous=None):
    """Use public program bytes only. The previous installation is never read."""
    from tools.build_update import program_files,path,reverse,restore_program
    current=program_files()
    edits={}
    for k,h in sorted(r.DEFAULTS.items()):
        if k in before:continue
        new=current[path(k)]
        if r.digest(new)==h:continue
        r.require(previous is not None,'provide --previous-programs for '+k)
        f=previous.resolve()/path(k)
        r.require(f.resolve()==f and f.is_file() and f.stat().st_size<=2*1024**2,'not a public program')
        old=f.read_bytes()
        r.require(r.digest(old)==h,'unknown previous program '+k)
        edits[k]=reverse(old,new)
        r.require(restore_program(k,new,edits[k])==old,'reverse check')
    return edits

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('target')
    parser.add_argument('stable',type=Path)
    parser.add_argument('earlier',nargs='*',type=Path)
    parser.add_argument('--previous-programs',type=Path,help='Public component tree from the reviewed baseline')
    args=parser.parse_args()
    base,_=prepare(args.target,args.stable,())
    edits=extensions(base,args.previous_programs)
    base,extra=prepare(args.target,args.stable,args.earlier,introduced=edits)
    for name,value in [('release_base',base),('release_compatible',extra),('release_extensions',edits)]:
        (HERE/(name+'.json')).write_text(json.dumps(value,indent=2,sort_keys=True)+'\n','utf8',newline='\n')
