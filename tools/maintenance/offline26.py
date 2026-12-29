"""Run one suite in an extracted development tree. Python -IB. Never install anything."""
import ipaddress
import hashlib
import subprocess
import os
from pathlib import Path
import sys
import unittest

def local_only(name,args):
    if name in ('socket.connect','socket.bind','socket.getaddrinfo'):
        target=args[0] if name=='socket.getaddrinfo' else args[1][0]
        if target=='localhost' or ipaddress.ip_address(target).is_loopback:
            return
        raise RuntimeError('external connection disabled')
    if name=='subprocess.Popen':
        argv=args[1]
        def exact(*v):
            return (argv==list(v) or argv==subprocess.list2cmdline(v)) and (args[0] is None or Path(args[0])==Path(v[0]))
        if exact('node','tests/monitor-menu.cjs'):
            return
        sb=os.environ.get('TID_SB')
        if (sb and exact(sb,'check','-c','stdin') and Path(sb).is_absolute()
            and hashlib.sha256(Path(sb).read_bytes()).hexdigest()=='221a7ecb4e3caa723f77976ed4e085d625f54d776d1425492aeef4a90cb814d6'):
            return
        if (args[2] and Path(args[2]).resolve().parent==Path(os.environ['TEMP']).resolve()
            and exact('powershell.exe','-NoProfile','-ExecutionPolicy','RemoteSigned','-File',str(Path(args[2])/'run.ps1'))):
            return
        raise RuntimeError('unapproved child process')
    if name in ('os.system','os.startfile'):
        raise RuntimeError('no external calls')

if __name__=='__main__':
    names=sys.argv[1:]
    sys.addaudithook(local_only)
    for k in ('TID_TEST_PLUTON','TID_RCLONE_TEST','TEST_MONITORS'):
        os.environ.pop(k,None)
    if os.environ.get('TID_TEST_LIBS'):
        sys.path.append(os.environ['TID_TEST_LIBS'])
    sys.path[:0]=[str(Path(s).resolve()) for s in (
        'tests','server','guard/portable','tools','guard','guard/panel','storage','.')]
    if names[:1]==['--previous-installer']:
        import test_install_off
        test_install_off.OUT=Path(names[1]).resolve(strict=True)
        names=['test_install_off']
    unittest.main(module=None,argv=['tests',*names],verbosity=2)
