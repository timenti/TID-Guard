"""Local latch, deliberately no web/CLI unlock or default physical mapping.
Only attach to a proven post-boot USR source. This module owns no network service.
The backend must bring up the gate BEFORE starting any nonlocal listener at boot.
"""
from pathlib import Path
import os,stat,tempfile,time
RESTORED_SECONDS=2.

class Release:
    """Emit once per stable short press after an observed post-boot idle period."""
    def __init__(self):
        self.idle=self.start=self.up=None
        self.last=-10
        self.armed=False

    def read(self,pressed,now):
        if type(pressed) is not bool or now<self.last or now-self.last>.25:
            self.idle=self.start=self.up=None
            self.armed=False
        self.last=now
        if type(pressed) is not bool:return False
        if not self.armed:
            if pressed:self.idle=None
            elif self.idle is None:self.idle=now
            elif now-self.idle>=.6:self.armed=True
            return False
        if pressed:
            self.up=None
            if self.start is None:self.start=now
        elif self.start is not None:
            if self.up is None:self.up=now
            if now-self.up>=.045:
                duration=self.up-self.start
                self.start=self.up=None
                self.idle=now
                self.armed=False
                return .055<=duration<=1.2
        return False

class Latch:
    """Opening always requires a fresh, physical release and revoked previous generation."""
    def __init__(self,root,backend,paint,clock=time.monotonic):
        self.path=Path(root)/'isolation'
        self.backend=backend
        self.clock=clock
        self.paint=paint
        self.button=Release()
        self.state='fault'
        self.busy=False
        self.show_at=clock()
        self.reason=''

    def persist(self,value):
        folder=self.path.parent
        st=folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or os.name=='posix' and (st.st_uid!=os.geteuid() or st.st_mode & 0o077):
            raise PermissionError('unsafe local state directory')
        fd,name=tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(fd,'wb') as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name,self.path)
            if os.name=='posix':
                fd=os.open(folder,os.O_DIRECTORY|os.O_RDONLY)
                try:os.fsync(fd)
                finally:os.close(fd)
        finally:Path(name).unlink(missing_ok=True)

    def display(self,mode):
        self.state=mode
        self.show_at=self.clock()
        self.paint(mode,0.)

    def tick(self):
        elapsed=max(0,self.clock()-self.show_at)
        if self.state=='restored' and elapsed>=RESTORED_SECONDS:self.display('normal')
        elif self.state!='normal':self.paint(self.state,elapsed)

    def boot(self):
        # Missing, partial, replaced or unknown state never opens the network.
        self.backend.seal()
        try:
            st=self.path.lstat()
            permitted=(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and
                (os.name!='posix' or (st.st_uid==os.geteuid() and not st.st_mode&0o077)))
            opened=permitted and self.path.read_bytes()==b'local-open-v1\n'
        except OSError:opened=False
        if not opened:return self._close()
        try:
            if not self.backend.ready():raise RuntimeError('gate unavailable')
            self.backend.resume()
            self.display('normal')
        except Exception:self._close(True)

    def _close(self,fault=False):
        # Attempt every containment step even if one of them fails.
        if not fault:self.reason=''
        def remember(default):
            if not self.reason:self.reason=getattr(self.backend,'failure_stage',lambda:None)() or default
        for op in (lambda:self.persist(b'blocked-v1\n'),self.backend.seal,self.backend.quiesce,
                   self.backend.revoke):
            try:op()
            except Exception as error:
                remember('IO')
                print('isolation failure',getattr(op,'__name__','latch'),type(error).__name__,flush=True)
                fault=True
        try:
            if not self.backend.closed():
                remember('FV')
                fault=True
        except Exception:
            remember('FV')
            fault=True
        self.display('fault' if fault else 'blocked')

    def sample(self,pressed):
        if self.busy or not self.button.read(pressed,self.clock()):return
        self._physical_release()

    def _physical_release(self):
        if self.busy:return
        self.busy=True
        try:
            if self.state in ('normal','restored'):self._close()
            else:
                try:
                    self.reason=''
                    if not self.backend.closed():raise RuntimeError('isolation incomplete')
                    self.backend.revoke()
                    if not self.backend.ready():raise RuntimeError('fresh authorization unavailable')
                    self.backend.resume()
                    self.persist(b'local-open-v1\n')
                    self.display('restored')
                except Exception as error:
                    self.reason=getattr(self.backend,'failure_stage',lambda:None)() or 'RX'
                    print('restore failure',type(error).__name__,flush=True)
                    self._close(True)
        finally:
            self.busy=False
            self.button=Release()



