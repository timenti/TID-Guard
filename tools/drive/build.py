"""Reproducible Windows TID storage backend. Requires Go, an empty build folder and Internet on the build PC only."""
from pathlib import Path
import hashlib, os, sys, json, shutil, subprocess
HERE=Path(__file__).resolve().parent
MOD='github.com/rclone/rclone@v1.76.0'
SUM='h1:Gabl7KmhxyOXyMtFNA/s6wZ3LZ/2x0NP7xZLNEW3Guo='
def patch(path, *edits):
    text=path.read_text(encoding="utf-8")
    for a,b in edits:
        if text.count(a)!=1: raise ValueError(f'Unexpected upstream source {path.name} {a}')
        text=text.replace(a,b)
    path.chmod(0o600)
    path.write_text(text,encoding="utf-8",newline="\n")
def build(go,base):
    if os.name!="nt" or base.exists():raise ValueError("use a new Windows build directory")
    base.mkdir(parents=True)
    env=dict(os.environ, CGO_ENABLED="0",GOOS="windows", GOARCH="amd64",GOTOOLCHAIN="local",
             GOPROXY="https://proxy.golang.org",GOSUMDB="sum.golang.org",GOFLAGS="",GOWORK="off")
    def run(*args,place=base):
        return subprocess.check_output([go,*args],env=env,cwd=place,text=True)
    mod=json.loads(run("mod","download","-json",MOD))
    if mod['Sum']!=SUM:raise ValueError("Unexpected upstream version")
    src=base/'src'
    # Extract the pinned module independently of an existing development tree.
    shutil.unpack_archive(mod['Zip'],base/'upstream','zip')
    (base/'upstream'/MOD).rename(src)
    for name,dest in [('tid_mount.go',src),('publication.go',src/'vfs')]:
        shutil.copyfile(HERE/name,dest/name)
    patch(src/'vfs'/'write.go',
        ('type WriteFileHandle struct {','type WriteFileHandle struct {\n\ttid *tidPublication'),
        ('fh.file.addWriter(fh)','fh.tid = &tidPublication{done: make(chan struct{})}\n\tfh.file.addWriter(fh)'),
        ('fh.file.delWriter(fh)','fh.tid.err = err\n\t\tfh.file.delWriter(fh)\n\t\tclose(fh.tid.done)'))
    patch(src/'vfs'/'file.go', *[(line,line+'\n\tif err = f.awaitTIDPublication(); err != nil {return nil,err}') for line in [
        'func (f *File) openRead() (fh *ReadFileHandle, err error) {',
        'func (f *File) openWrite(flags int) (fh *WriteFileHandle, err error) {']])
    out=base/'rclone.exe'
    run("build","-mod=readonly","-tags","cmount","-trimpath","-buildvcs=false","-ldflags","-s -w -X github.com/rclone/rclone/fs.Version=v1.76.0-tid.26.3","-o",str(out),"tid_mount.go",place=src)
    shutil.copyfile(src/'COPYING',base/'COPYING')
    print(run("version").strip(),MOD,hashlib.sha256(out.read_bytes()).hexdigest())
if __name__=='__main__':build(sys.argv[1],Path(sys.argv[2]).resolve())
