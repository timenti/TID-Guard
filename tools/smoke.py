"""Linux CI only. No systemd changes, mail delivery, hardware or existing profiles."""
import asyncio
import base64
from contextlib import asynccontextmanager,closing
import hashlib
import sqlite3
import stat
from cryptography.fernet import Fernet, InvalidToken
import fcntl
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from zipfile import ZipFile

import aiohttp
import suite


async def run(root):
    args = SimpleNamespace(domain="example.org", native_port=443, usb_kvm="192.168.56.1",
                           usb_windows="192.168.56.2", smtp_host="smtp.example.org",
                           sender="sender@example.org", smtp_user=None)
    hosts = suite.stage(root, args, "0" * 64)
    def at(path):
        return root / path.relative_to("/")
    app, files, cfg = map(at, (suite.APP, suite.FILES, suite.CONF))
    proxy=(cfg/'Caddyfile').read_text()
    assert proxy.count('reverse_proxy 127.0.0.1:28700') == 2
    assert proxy.count('reverse_proxy 127.0.0.1:28445') == 1
    assert 'handle @share' in proxy and 'method GET HEAD' in proxy
    assert proxy.count('reverse_proxy 127.0.0.1:28502') == 1
    subprocess.run(["systemd-analyze", "verify", *(at(suite.SYSTEM) / name for name in suite.UNITS)], check=True)
    for directory in (files, at(suite.STATE), at(suite.RUNTIME)):
        directory.mkdir(mode=0o700, parents=True)
    sys.path.insert(0, str(app / "storage"))
    from first_setup import initialize
    import exchange_usb_guard
    from exchange_core import ExchangeError
    os.environ["TID_SUITE_STORAGE"] = "1"
    with open("/etc/tid-suite/usb.lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with exchange_usb_guard.usb_activity():
                raise AssertionError("USB transfer should be paused during exclusive access")
        except ExchangeError as error:
            assert error.code == "hardware_busy"
    with exchange_usb_guard.usb_activity():
        pass
    storage = app / "storage"
    py = [sys.executable, "-EBs"]
    s3 = [*py, str(storage / "exchange_s3.py"), "--root", str(files)]
    subprocess.run([*s3, "provision", "--config", files / "s3.json", "--endpoint", "https://" + hosts[2]], check=True)
    first = files / "first"
    initialize(files, app / "Windows-Setup.zip", first, secrets.token_urlsafe(27))
    with ZipFile(first / "Windows-Setup-private.zip") as z:
        assert {"Setup.cmd", "Windows-connection.json", "monitor-pairing.token", "Storage/HostBridge.cs"} <= set(z.namelist())
        assert z.read("monitor-pairing.token") == (first / "monitor-token").read_bytes()
        profile = json.loads(z.read("Windows-connection.json").decode("utf-8-sig"))
        assert "s3" not in profile
        assert profile["host"]["usb_host_ipv4"] == args.usb_windows
        assert profile["storage_origin"] == "https://" + hosts[1]
    with ZipFile(app / "Windows-Setup.zip") as z:
        assert "monitor-pairing.token" not in z.namelist() and "Windows-connection.json" not in z.namelist()
    try:
        initialize(files, app / "Windows-Setup.zip", first)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Re-exported existing installation")
    suite.write(first / "smtp-password", secrets.token_hex(18), 0o600)
    env = dict(os.environ, CREDENTIALS_DIRECTORY=str(first), TID_SUITE_STORAGE="1", TID_WINDOWS_READER="1")
    @asynccontextmanager
    async def services():
        procs = []
        try:
            for cmd in ([*py, storage / "exchange_server.py", "--root", files, "serve", "--config", cfg / "storage.json"],
                        [*s3, "serve", "--config", files / "s3.json"],
                        [*py, app / "guard/guard_launch.py", "--config", cfg / "guard.json"]):
                procs.append(subprocess.Popen(cmd, env=env))
            for _ in range(300):
                assert all(p.poll() is None for p in procs), "service exited during startup"
                try:
                    for port in suite.PORTS:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            pass
                    break
                except OSError:
                    await asyncio.sleep(.1)
            else:
                raise TimeoutError("service startup")
            assert (at(suite.RUNTIME) / "approval.sock").is_socket()
            yield
        finally:
            for process in procs:
                if process.poll() is None:
                    process.terminate()
            for process in procs:
                process.wait(timeout=10)

    async with services():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
            base = "http://127.0.0.1:28700"
            for path, file in [("/", "web/index.html"), ("/assets/tid-shell.js", "web/assets/tid-shell.js"),
                               ("/exchange/", "exchange/index.html")]:
                async with client.get(base + path, headers={"Host": hosts[0]}) as response:
                    assert response.status == 200 and await response.read() == (app / "guard" / file).read_bytes()
            async with client.ws_connect(base + "/guard/channel", headers={"Host": hosts[0]},
                                         origin="https://" + hosts[0]) as ws:
                greeting = await ws.receive_json()
                assert greeting["type"] == "hello" and greeting["ownerSetup"] is True
            async with client.get(base + '/', headers={'Host': hosts[1]}) as response:
                assert response.status == 200 and b'storage-entry.js' in await response.read()
            async with client.ws_connect(base + '/guard/channel', headers={'Host':hosts[1]},
                                         origin='https://' + hosts[1]) as ws:
                assert (await ws.receive_json())['type']=='hello'
            api='http://127.0.0.1:28445'
            # A denial closes the transport. The next POST must use a fresh connection.
            for _ in range(5):
                async with client.get(api+'/', headers={'Host':hosts[1]}) as response:
                    assert response.status==403 and response.headers.get('Connection','').lower()=='close'
                    await response.read()
                async with client.post(api+'/api/login', headers={'Host':hosts[1]},json={}) as response:
                    assert response.status==403 and response.headers.get('Connection','').lower()=='close'
                    await response.read()
            # Only the disposable installer profile under this temporary directory is used.
            guard={'Host':hosts[0],'Authorization':'Bearer '+json.loads((first/'exchange-owner').read_text())['token']}
            async with client.get(api+'/api/volumes',headers=guard) as response:
                assert response.status==200 and (await response.json())['ok']
            from botocore.auth import S3SigV4Auth
            from botocore.awsrequest import AWSRequest
            from botocore.credentials import Credentials
            sample=json.loads((files/'s3.json').read_text())
            async def devices(action,physical=False,**data):
                path='/api/guard/devices' if physical else '/api/devices'
                async with client.post(api+path, headers=guard,json=dict(action=action,**data)) as response:
                    assert response.status==200,(action,response.status)
                    return await response.json()
            assert (await devices('list'))['legacy'] is False
            ticket=await devices('create',kind='phone',mode='auto',name='Test',
                                 rights=['download','upload'],volumes=['builtin'])
            row=(await devices('show',True))['device']
            assert row['id']==ticket['id']
            await devices('approve',True,id=row['id'],version=row['version'])
            personal=await devices('claim',id=row['id'],ticket=ticket['ticket'])
            signer=S3SigV4Auth(Credentials(personal['access'],personal['secret']),'s3',sample['region'])
            async def signed(method,expected):
                from urllib.parse import quote
                path=quote('/kvm/Portable KVM/KVM/Встроенный накопитель/tid-check.txt')
                payload=b'Guard test' if method=='PUT' else b''
                request=AWSRequest(method=method,url='https://'+hosts[2]+path,data=payload,headers={'Host':hosts[2]})
                signer.add_auth(request)
                async with client.request(method,'http://127.0.0.1:28502'+path,headers=dict(request.headers),data=payload) as reply:
                    assert reply.status==expected,(method,reply.status,expected)
                    if method=='GET' and expected==200: assert await reply.read()==b'Guard test'
            await signed('PUT',200)
            await signed('DELETE',403)
            assert (await devices('storage_info',True))['policy']['mode']=='full'
            async with client.post(api+'/api/s3/policy',headers=guard,json={'mode':'off','revision':0}) as res:
                assert res.status==403
            for revision,mode in enumerate(('read','off','full')):
                async with client.post(api+'/api/guard/devices',headers=guard,json={'action':'storage_mode','mode':mode,'revision':revision}) as response:
                    assert response.status==200 and (await response.json())['policy']['mode']==mode
                await signed('GET',403 if mode=='off' else 200)
                if mode!='full': await signed('PUT',403)
            async with client.post(api+'/api/guard/devices',headers=guard,json={'action':'storage_mode','mode':'off','revision':0}) as response:
                assert response.status==409
            await signed('GET',200)
            async with client.get(api+'/api/guard/audit',headers=guard) as response:
                assert {'s3_ok','mode_full','mode_off','mode_read'}<={r[2] for r in (await response.json())['events']}
        print("OK: new install, paired Windows package, Guard, LCD socket, Storage, S3 and web assets")

    # Only the disposable installer has stopped. No live installation,
    # credentials directory or existing access database is an input.
    sys.path.insert(0,str(app / "guard"))
    from guard_auth import AuthStore
    state=at(suite.STATE)
    account=AuthStore(state / 'auth.sqlite3')
    assert not account.owner_exists()
    account.create_user('TestOwner',secrets.token_urlsafe(27),
                        base64.b32encode(secrets.token_bytes(20)).decode(),'owner')
    restore_fixture(root,at)
    async with services():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as client:
            async with client.ws_connect(base+'/guard/channel',headers={'Host':hosts[0]},
                                         origin='https://'+hosts[0]) as ws:
                greeting=await ws.receive_json()
                assert greeting['type']=='hello' and greeting['ownerSetup'] is False
            assert (await devices('storage_info',True))['policy']['mode']=='full'
            await signed('GET',200)
            await signed('DELETE',403)
            await signed('GET',200)
    print("OK: offline restore, owner retained, same test device, read preserved, delete denied")


def restore_fixture(root,at):
    """Cold recovery rehearsal limited to the throwaway smoke installation.

    No CLI paths, transport, external recipient or persistent decryption key.
    Databases are closed. Runtime files and user volumes are never replaced.
    """
    assert root.name.startswith('tid-ci-') and root.resolve()==root
    state,files,config=map(at,(suite.STATE,suite.FILES,suite.CONF))
    profile=root/'var/lib/tid-panel'
    profile.mkdir(mode=0o700)
    suite.write(profile/'prefs.json',b'{"delay":5,"level":61}',0o600)
    suite.write(profile/'updates.enabled',b'0\n',0o600)
    databases=[state/'auth.sqlite3',state/'tid-events.sqlite',
               *(files/'metadata'/n for n in ('auth.sqlite','guard-devices.sqlite','state.sqlite'))]
    paths=[*databases,profile/'prefs.json',profile/'updates.enabled',
           config/'guard.json',config/'storage.json',config/'Caddyfile',
           *(at(suite.SYSTEM)/n for n in suite.UNITS)]
    def describe(path):
        st=path.lstat()
        assert path.is_relative_to(root) and path.resolve()==path
        assert stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<8*1024**2
        return (hashlib.sha256(path.read_bytes()).hexdigest(),stat.S_IMODE(st.st_mode),
                st.st_uid,st.st_gid)
    def intact(path):
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            assert db.execute('PRAGMA integrity_check').fetchall()==[('ok',)]
    for path in databases:
        assert all(not Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal'))
        intact(path)
    expected=[describe(p) for p in paths]
    sealer=Fernet(Fernet.generate_key())
    archive=root/'local-drill.bin'
    with archive.open('xb') as f:
        os.fchmod(f.fileno(),0o600)
        # Bind each object to its exact position and to this rehearsal.
        for i,path in enumerate(paths):
            f.write(sealer.encrypt(i.to_bytes(4,'big')+path.read_bytes())+b'\n')
        f.flush()
        os.fsync(f.fileno())
    assert stat.S_IMODE(archive.stat().st_mode)==0o600
    sealed=archive.read_bytes().splitlines()
    def unpack(cipher,records,dest):
        assert len(records)==len(paths)
        dest.mkdir(mode=0o700)
        for i,(p,item) in enumerate(zip(paths,records)):
            body=cipher.decrypt(item)
            assert body[:4]==i.to_bytes(4,'big')
            restored=dest/p.relative_to(root)
            suite.write(restored,body[4:],expected[i][1])
            assert describe(restored)==expected[i]
            if p in databases:intact(restored)
    for name,cipher,records in [('wrong',Fernet(Fernet.generate_key()),sealed),
                                ('short',sealer,[*sealed[:-1],sealed[-1][:-30]])]:
        try:unpack(cipher,records,root/name)
        except InvalidToken:pass
        else:raise AssertionError('expected rejection')
        assert [describe(p) for p in paths]==expected
    target=root/'verified'
    unpack(sealer,sealed,target)
    user_file=files/'published'/'after-backup.txt'
    suite.write(user_file,b'owner edit after backup',0o600)
    outside=(describe(user_file),user_file.stat().st_ino)
    # Simulate the missing files, preserving the originals for the duration
    # of this ephemeral test. All replacements are offline in the test root.
    for i,p in enumerate(paths):
        p.rename(root/('retained-'+str(i)))
        (target/p.relative_to(root)).rename(p)
    assert [describe(p) for p in paths]==expected
    for p in databases:intact(p)
    assert (describe(user_file),user_file.stat().st_ino)==outside
    print('OK: 5 SQLite stores, 2 preferences, 3 configuration files, 3 units, wrong key and truncation rejected')


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tid-ci-") as directory:
        asyncio.run(run(Path(directory)))
