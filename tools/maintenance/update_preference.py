"""Per-device opt-in is separate from application files and the rollback tree."""
import os,tempfile,stat
from pathlib import Path
class Preference:
    name="updates.enabled"
    def __init__(self,existing_settings_directory):
        self.home=Path(existing_settings_directory)
        if self.home.resolve()!=self.home or not self.home.is_dir():raise ValueError('settings directory')
        self.file=self.home/self.name
    def read(self):
        try:
            st=self.file.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size!=2 or st.st_nlink!=1:return False
            return self.file.read_bytes()==b'1\n'
        except OSError:return False
    def set_enabled(self,value):
        if type(value)!=bool:raise TypeError('boolean expected')
        if self.file.is_symlink():raise ValueError('settings path')
        staged=None
        try:
            with tempfile.NamedTemporaryFile(dir=self.home,delete=False) as f:
                staged=Path(f.name)
                f.write(b'1\n' if value else b'0\n')
                f.flush();os.fsync(f.fileno())
            os.replace(staged,self.file)
            if os.name=='posix':
                fd=os.open(self.home,os.O_DIRECTORY|os.O_RDONLY)
                try:os.fsync(fd)
                finally:os.close(fd)
        finally:
            if staged:staged.unlink(missing_ok=True)
        if self.read()!=value:raise OSError('setting was not saved')

class BetaPreference(Preference):
    name='updates.beta'

def beta_enabled(home):
    return BetaPreference(home).read() if home.is_dir() else False
