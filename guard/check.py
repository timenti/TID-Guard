"""Guard offline assembly test. No ports, real accounts, secrets or input devices."""
import asyncio
import os
import sys
import uuid
from pathlib import Path
import tempfile

from guard_gateway import GuardConfig, create_app, GATEWAY
from guard_auth import AuthStore, AuthError
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from guard_smtp import SmtpDelivery
import time
from guard_history import History, page
import guard_picker
import guard_storage
import guard_monitors
import guard_projection
import guest_policy
import guard_reader


async def check_reader():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    import windows_read
    address = "\0tid.test." + uuid.uuid4().hex

    async def accept(reader, writer):
        await guard_reader.serve(None, reader, writer)

    async def monitor(_http, target):
        assert target[0] in ("/console", "/list")
        if target[0] == "/console":
            return 200, {"state": "unlocked"}
        return 200, {"monitors": [{"id": 2, "width": 1920, "height": 1080}]}

    listener = await asyncio.start_unix_server(accept, path=address, limit=256)
    with patch.object(windows_read, "ADDRESS", address), patch.object(guard_reader, "monitor_response", monitor), \
            patch("pwd.getpwnam", return_value=SimpleNamespace(pw_uid=os.geteuid())):
        async with listener:
            assert (await asyncio.to_thread(windows_read.status))["verified"]
            info, image = await asyncio.to_thread(windows_read.run, {"kind": "monitors"})
            assert info["monitors"][0]["id"] == 2 and image is None
            try:
                await asyncio.to_thread(windows_read.fetch, {"kind":"input"})
            except ValueError:
                pass
            else:
                raise AssertionError("Reader must not forward input")


async def check_visits(gateway):
    from guard_visits import VisitLimit
    limiter=VisitLimit()
    when=100
    for wait in (60,86400,7*86400):
        for i in range(4):assert limiter.accept('192.0.2.1',when)
        assert not limiter.accept('192.0.2.1',when)
        assert not limiter.accept('192.0.2.1',when+wait-1)
        assert limiter.accept('192.0.2.2',when)
        when+=wait
    assert not limiter.accept('192.0.2.1',when)
    assert limiter.lift('192.0.2.1') and limiter.accept('192.0.2.1',when)
    for i in range(2300):limiter.accept('2001:db8::'+format(i,'x'),when)
    assert len(limiter.rows)==2048
    from guard_visits import Visitors
    from unittest.mock import AsyncMock
    import json
    vis=Visitors(gateway)
    for selection in (list(guest_policy.TOOLS), [], ['storage'], ['mouse'], None):
        now=time.monotonic()
        ch=SimpleNamespace(principal=None,closing=False,deadline=now+50,
            socket=SimpleNamespace(closed=False),visit_key='fixture',nonce='fixture',
            visit_code='123456',source='192.0.2.1',ask_email=None,waiting_guest=None,send=AsyncMock())
        wire=asyncio.StreamReader()
        responses=[]
        def receive(data,responses=responses,ch=ch):
            if not responses:vis.pending=ch
            responses.append(json.loads(data))
        writer=SimpleNamespace(is_closing=lambda:False,write=receive,drain=AsyncMock())
        packet=dict(op='allow',id='fixture',minutes=17)
        if selection is not None:packet['tools']=selection
        invalid=[dict(packet,tools=x) for x in (None,{},['storage','storage'],['invalid'],[1])]
        invalid.extend([dict(packet,id='expired'),dict(packet,minutes=721)])
        for data in [dict(op='listen'),*invalid,packet,packet]:
            wire.feed_data(json.dumps(data).encode()+b'\n')
        wire.feed_eof()
        with patch.object(gateway,'channels',[ch]):
            await vis.panel(wire,writer,0)
        assert [r['ok'] for r in responses]==[True]+[False]*len(invalid)+[True,False]
        assert ch.tid_tools==tuple(selection if selection is not None else guest_policy.STANDARD)
        assert gateway.owns(ch) and now+17*60<=ch.visit_end<now+17*60+5
        assert guest_policy.enabled(ch,'storage')==('storage' in ch.tid_tools)
        assert gateway.detach(ch)


async def check_parallel(root):
    """Run the actual authorization paths, including panel and per-user replacement."""
    import secrets
    from guard_gateway import Channel
    from guard_auth import generate_totp_secret
    from guard_visits import set_automatic
    from unittest.mock import AsyncMock
    store=AuthStore(root/'parallel.db',scrypt_n=16384,scrypt_p=1)
    owner,manual,auto=[store.create_user(name,secrets.token_urlsafe(24),generate_totp_secret(),role)
                       for name,role in [('primary','owner'),('alpha','guest'),('bravo','guest')]]
    assert set_automatic(store,auto.user_id,auto.revision,True)
    g=create_app(GuardConfig('https://guard.example.org','https://127.0.0.1',root),store)[GATEWAY]
    g.physical.gateway=g
    v=g.visitors
    v.reader=asyncio.StreamReader()
    v.writer=SimpleNamespace(is_closing=lambda:False)
    def connect():
        socket=SimpleNamespace(send_json=AsyncMock(),close=AsyncMock(),closed=False)
        ch=Channel(g,socket,'192.0.2.1')
        g.channels.add(ch)
        return ch
    def listen():
        v.ready=True
        v.next_allowed=0
        v.until=time.monotonic()+15
    a,b,c,d=[connect() for _ in range(4)]
    await g.authorize(a,owner)
    await g.authorize(c,auto)
    listen()
    await v.request(d)
    assert await v.decide(d.visit_key,True,17,tools=['monitors'])
    listen()
    await g.authorize(b,manual)
    assert v.pending is b and not b.principal
    assert await v.decide(b.visit_key,True)
    assert len(g.controllers)==4 and d.tid_tools==('monitors',)
    listen()
    try:
        await v.request(connect())
    except AuthError as exc:
        assert exc.code=='visit_denied'
    else:
        raise AssertionError('second one-time visitor')
    new=connect()
    await g.authorize(new,auto)
    assert c.closing and len(g.controllers)==4 and not g.detach(c)
    assert (await g.physical.local_session(dict(op='disconnect',id=b.display_id),0))['ok']
    assert b.closing and len(g.controllers)==3
    for ch in [a,new,d]:
        ch.require_authorized()
        await ch.close('expired')
    assert not g.controllers
    print('Parallel owner, two named guests, visit, replacement and disconnect OK')


async def check_recovery(root):
    """Exercise both recovery paths with disposable accounts and no external delivery."""
    import secrets
    from unittest.mock import AsyncMock
    from guard_auth import totp_code
    from guard_gateway import Channel
    for purpose,decision in [('password_reset','approve'),('owner_recover','approve'),
                             ('owner_recover','reject'),('password_reset','cancel'),
                             ('password_reset','expire'),('owner_recover','close')]:
        store=AuthStore(root/(purpose+decision+'.sqlite'),scrypt_n=16384,scrypt_p=1,account_burst=30)
        email='local@example.org'
        password=secrets.token_urlsafe(28)
        start=time.time()-90
        binding=secrets.token_urlsafe(32)
        challenge,code=store.start_mail(email,password,'signup','owner_enroll',binding,now=start)
        proof=store.confirm_mail(challenge,binding,code,now=start)
        setup=store.begin_local_enrollment(proof,now=start)
        store.confirm_local_enrollment(setup,totp_code(setup.secret,start),now=start)
        app=create_app(GuardConfig('https://guard.example.org','https://127.0.0.1',root),store)
        gw=app[GATEWAY]
        gw.mail=SimpleNamespace(send_code=AsyncMock())
        sock=SimpleNamespace(send_json=AsyncMock(),close=AsyncMock(),closed=False)
        channel=Channel(gw,sock,'192.0.2.1')
        gw.channels.add(channel)
        send=channel.authentication_request
        reset=purpose=='password_reset'
        if reset:
            await send('password_reset_start',dict(email=email,code=totp_code(setup.secret)))
        else:
            await send('enroll_start',dict(email=email,password=password,intent='recovery',mode='existing'))
        local=gw.physical.decide({'op':'current'},0)['request']
        first=sock.send_json.call_args.args[0]
        assert local['purpose']==purpose and first['step']=='physical' and 'matchCode' not in first
        gw.mail.send_code.assert_not_awaited()
        task=channel.physical_task
        packet=dict(op='decision',id=local['id'],version=local['version'],decision='approve')
        if decision=='cancel':
            await send('auth_cancel',{})
        elif decision=='close':
            await channel.close('disconnected')
        else:
            if decision=='expire':
                gw.physical.pending.expires_at=time.time()-1
                assert not gw.physical.decide(packet,0)['ok']
            else:
                packet['decision']=decision
                assert gw.physical.decide(packet,0)['accepted']
            await asyncio.wait_for(task,5)
        assert not gw.physical.decide(packet,0)['ok']
        if decision!='approve':
            gw.mail.send_code.assert_not_awaited()
            assert channel.flow is None
            continue
        gw.mail.send_code.assert_awaited_once()
        data=gw.mail.send_code.call_args.args
        assert data[:3]==(channel.session_binding,purpose,email)
        assert channel.flow.phase==('reset_mail' if reset else 'mail')
        if reset:
            await send('password_reset_confirm',dict(code=data[3],newPassword=secrets.token_urlsafe(28)))
            assert channel.principal is None and sock.send_json.call_args.args[0]['action']=='password_reset'
        else:
            await send('enroll_mail',dict(code=data[3]))
            assert channel.flow.phase=='totp' and gw.physical.pending is None
            await channel.cancel_flow()
    print('Local recovery checks passed, delivery mocked')


async def check():
    await check_reader()
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        await check_recovery(root)
        await check_parallel(root)
        store = AuthStore(root / "accounts.db")
        mail_file = root / "mail-fixture"
        mail_file.write_bytes(b"fixture")
        smtp = SmtpDelivery(host="smtp.example.org", sender="mail@example.org", password_file=mail_file)
        await smtp.start()
        with patch("guard_smtp.smtplib.SMTP_SSL") as transport:
            client = transport.return_value.__enter__.return_value
            client.send_message.return_value = {}
            await smtp.send_code("x" * 36, "owner_enroll", "test@example.org", "123456",
                                 "00000000-0000-4000-8000-000000000001")
            assert client.send_message.call_count == 1
            assert client.send_message.call_args.kwargs["to_addrs"] == ["test@example.org"]
        await smtp.close()
        assert not store.owner_exists()
        events = History(root / "events.db")
        events.write("Вход", source="192.0.2.1", note="Demo")
        events.write("Выход", source="192.0.2.1", note="Demo")
        rows = page(root / "events.db")
        assert [row[2] for row in rows] == ["Выход", "Вход", "Запуск"]
        config = GuardConfig("https://guard.example.org", "https://127.0.0.1", root)
        app = create_app(config, store)
        gateway = app[GATEWAY]
        gateway.physical.gateway = gateway
        await check_visits(gateway)
        users = []
        for uid, role in [(1, "owner"), (2, "guest"), (3, "guest"), (-1, "guest")]:
            principal = SimpleNamespace(user_id=uid, role=role, email="", username="test",
                                        auth_kind="physical_visit" if uid == -1 else "local")
            channel = SimpleNamespace(principal=principal, closing=False, socket=SimpleNamespace(closed=False),
                                      display_id=str(uid), source="192.0.2.1", authorized_at=time.monotonic())
            gateway.attach(channel)
            users.append(channel)
        assert len(gateway.controllers) == 4 and all(gateway.owns(ch) for ch in users)
        for ch in users:
            try:
                gateway.attach(ch)
            except AuthError:
                pass
            else:
                raise AssertionError("duplicate seat")
        latest = (await gateway.physical.local_session({"op": "sessions"}, 0))["session"]
        assert latest["total"] == 4 and latest["visit"]
        older = (await gateway.physical.local_session({"op": "sessions", "id": latest["id"], "step": 1}, 0))["session"]
        assert older["id"] == "3" and not older["visit"]
        assert gateway.detach(users[2]) and not gateway.owns(users[2])
        assert len(gateway.controllers) == 3 and gateway.owns(users[0])
        stale={'op':'disconnect_all','snapshot':latest['snapshot']}
        assert not (await gateway.physical.local_session(stale,0))['ok']
        current=(await gateway.physical.local_session({'op':'sessions'},0))['session']
        all_sessions={'op':'disconnect_all','snapshot':current['snapshot']}
        assert not (await gateway.physical.local_session(all_sessions,1))['ok']
        for c in gateway.controllers.values():c.close=AsyncMock()
        assert (await gateway.physical.local_session(all_sessions,0))['ok']
        for c in gateway.controllers.values():c.close.assert_awaited_once_with('revoked')
        assert any(r.canonical == "/guard/channel" for r in app.router.resources())
        assert len(set(guest_policy.TOOLS)) == 18
        assert {'storage_download','storage_upload','storage_delete'} <= set(guest_policy.OPTIONAL)
        assert 'storage_delete' not in guest_policy.STANDARD
        assert "storage" not in guest_policy.STANDARD
        mapping = guard_storage.map_request
        assert mapping("POST","/exchange/api/s3/policy","owner") is None
        assert mapping("POST","/exchange/api/guard/devices","owner") is None
        assert mapping("GET", "/exchange/api/files", "guest") is None
        assert mapping("GET", "/exchange/api/files", "guest", guest_read=True) == "/api/files"
        assert mapping("GET", "/exchange/api/explorer?trash=1", "guest", guest_read=True) is None
        assert mapping("POST", "/exchange/api/folders", "guest", guest_read=True) is None
        assert mapping("GET", "/exchange/api/windows/bundle", "guest", guest_read=True) is None
        assert guard_monitors.monitor_target("/guard/monitors/topology", "")[0] == "/topology"
        revision = "a" * 32
        switch = dict(tool="monitor_select", monitor=2, revision=revision)
        topology = dict(mode=2, revision=revision, monitors=[1, 2])
        with patch.object(guard_monitors, "monitor_response", new_callable=AsyncMock) as route:
            route.side_effect = [(200, {"state":"locked"})]
            assert "error" in await guard_monitors.monitor_command(None, switch)
            assert route.await_count == 1
            route.side_effect = [(200, {"state":"unlocked"}), (200, topology)]
            assert await guard_monitors.monitor_command(None, switch) == topology
            assert route.await_args.args[2] == {"mode": 2, "revision": revision}
            route.side_effect = [(200, {"state":"unlocked"}), (200, topology)]
            assert "error" in await guard_monitors.monitor_command(None, dict(switch, revision="b"*32))
            for bad_id in (True, 0, 65, 1.5):
                try:
                    await guard_monitors.monitor_command(None, dict(switch, monitor=bad_id))
                except ValueError:
                    continue
                raise AssertionError("Invalid display id")
        print("Guard · database, journal, channel, permissions and monitor route OK")


if __name__ == "__main__":
    asyncio.run(check())
