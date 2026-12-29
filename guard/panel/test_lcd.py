"""Offline panel acceptance. No hardware, real accounts, secrets or firewall rules."""
from pathlib import Path
import ast,sys,time,types,os,unittest,socket,tempfile,string
from unittest.mock import patch,Mock
ROOT=Path(__file__).resolve().parent
sys.path[:0]=[str(ROOT),str(ROOT/'apps/Guard')]
if os.name=='nt':sys.modules.setdefault('fcntl',types.SimpleNamespace())
import main
sys.modules['tid_home']=main
import isolation,desk,keyboard_ui,activity,loop
from PIL import ImageFont
from functools import lru_cache

@lru_cache(None)
def font(size,bold=False):
    base=Path(os.environ.get('LCD_FONTS','/usr/share/fonts/truetype/dejavu'))
    return ImageFont.truetype(str(base/('DejaVuSans'+('-Bold' if bold else '')+'.ttf')),size)
desk.font=font

class Loopback:
    """Actual TCP listener on 127.0.0.1 only. Test doubles for session revocation."""
    def __init__(self):
        self.address=('127.0.0.1',0)
        self.server=None
        self.peers=[]
        self.tickets=set()
        self.valid=True
    def seal(self):
        if self.server:self.server.close()
        self.server=None
    def quiesce(self):
        for peer in self.peers:peer.close()
        self.peers.clear()
    def closed(self):return not self.peers and not self.server and not self.tickets
    def revoke(self):self.tickets.clear()
    def ready(self):return self.closed() and self.valid
    def resume(self):
        self.server=socket.create_server(self.address)
        self.address=self.server.getsockname()
        self.server.settimeout(1)
    def client(self):
        c=socket.create_connection(self.address,.5)
        p,_=self.server.accept()
        self.peers.append(p)
        return c,p

class Checks(unittest.TestCase):
    def test_release_returns_directly_to_clock(self):
        state=Mock()
        def finish(focus,desk,sleeping):
            self.assertTrue(sleeping)
            return 4
        self.assertEqual(main.desktop(state,finish),0)
        with patch.object(main,'clock_stamp',15),patch.object(time,'monotonic_ns',return_value=25):
            for value,valid in [('bad',False),('10',False),('26',False),('20',True),('20',False)]:
                with patch.object(Path,'read_text',return_value=value):
                    if valid:
                        with self.assertRaises(main.ReturnClock):main.resume_clock(None,None)
                    else:main.resume_clock(None,None)

    def test_first_frame_precedes_poll(self):
        import home_loop
        from PIL import Image
        nav=Mock(last=0.)
        display=Mock()
        d=desk.Desk()
        d.paint=Mock()
        picture=Image.new('RGB',(320,172))
        class Done(Exception):pass
        def poll():
            display.show.assert_called_once_with(picture)
            raise Done
        d.poll=poll
        with patch.object(home_loop,'clock',return_value=picture),patch('panel.Screen'),self.assertRaises(Done):
            home_loop.run(-1,d,nav,display,Mock(),True)
        d.paint.assert_not_called()

    def test_phase_and_time(self):
        from isolation import RESTORED_SECONDS
        self.assertEqual(RESTORED_SECONDS,2)
        with patch.object(activity,'render') as render:
            for t,stage,step in [(0,'RV',1),(5,'NV',2),(31,'UA',2),(66,'DG',3),(72,'LG',4),(97,'TN',5)]:
                activity.isolation(font,'opening',t,stage)
                self.assertEqual(render.call_args.args[1],'blocked')
                self.assertEqual(render.call_args.kwargs['progress'],('opening',step,5))
                self.assertTrue(render.call_args.kwargs['detail'].endswith('%02d:%02d'%divmod(t,60)))
            for t,remain in [(0,2),(.99,2),(1,1),(1.99,1)]:
                activity.isolation(font,'restored',t)
                self.assertIn('через %d с'%remain,render.call_args.kwargs['detail'])
        for stage in activity.OPENING:
            im=activity.isolation(font,'opening',5,stage)
            self.assertEqual(im.size,(320,172))
            self.assertTrue(im.getpixel((2,86))[0]>180)

    def test_return_to_clock(self):
        import home_loop
        from PIL import Image
        class Done(Exception):pass
        def check_wakeup(notice,wake):
            with self.subTest(notice=notice,wake=wake):
                nav=Mock(last=0.)
                d=desk.Desk()
                now=0.
                hit=False
                history=[]
                def image(kind):
                    if not history or history[-1][0]!=kind:history.append((kind,now))
                    return Image.new('RGB',(320,172))
                def poll():
                    if notice:d.card=(6,('','mouse','MCP',''),2.65) if now<2.65 else None
                def read(touch,wait):
                    nonlocal hit,now
                    if history and history[-1][0]=='clock':raise Done
                    self.assertLess(now,12)
                    now+=max(.001,wait)
                    if wake and not hit and now>=3:
                        hit=True
                        nav.last=now
                        if wake=='wheel':return [],[1]
                        return [('down',4,4,now)],[]
                    return [],[]
                d.poll=poll
                d.paint=lambda f:image('card' if d.card else 'menu')
                nav.read=read
                with patch.object(home_loop,'clock',lambda *args:image('clock')),patch.object(
                        time,'monotonic',lambda:now),patch('panel.Screen'),self.assertRaises(Done):
                    home_loop.run(-1,d,nav,Mock(),Mock(),False)
                self.assertEqual([x[0] for x in history],['card' if notice else 'menu','clock'])
                if notice:self.assertLess(now,3.)
                else:self.assertTrue(4.79<=now-nav.last<=5.)
        for notice,wake in ((False,None),(True,None),(False,'wheel'),(False,'touch')):
            check_wakeup(notice,wake)

    def test_isolation(self):
        with tempfile.TemporaryDirectory() as root:
            b=Loopback()
            self.addCleanup(b.seal)
            self.addCleanup(b.quiesce)
            now=0
            def emit(mode,t):
                if mode!='normal':self.assertEqual(activity.isolation(font,mode,t).size,(320,172))
            def boot():
                c=isolation.Latch(root,b,emit,lambda:now);c.boot();return c
            c=boot()
            def samples(pressed,count):
                nonlocal now
                for _ in range(count):
                    now+=.02;c.sample(pressed)
            def press():
                samples(False,40);samples(True,7);samples(False,5)
            self.assertEqual(c.state,'blocked')
            samples(True,100);samples(False,40)
            samples(True,1);samples(False,5)
            samples(True,85);samples(False,10)
            self.assertTrue(b.closed())
            press()
            self.assertEqual(c.state,'restored')
            now+=3;c.tick()
            self.assertEqual(c.state,'normal')
            client,peer=b.client()
            with client:
                b.tickets.add('first')
                peer.sendall(b'OK');self.assertEqual(client.recv(2),b'OK')
                press()
                self.assertEqual(c.state,'blocked')
                try:self.assertEqual(client.recv(2),b'')
                except ConnectionResetError:pass
                with self.assertRaises(OSError):socket.create_connection(b.address,timeout=.25)
            c=boot()
            self.assertTrue(b.closed())
            b.valid=False;press()
            self.assertEqual(c.state,'fault')
            self.assertTrue(b.closed())
            c=boot()
            self.assertTrue(b.closed())
            b.valid=True;press()
            self.assertEqual(c.state,'restored')
            client,peer=b.client()
            with client:
                self.assertNotIn('first',b.tickets)
                b.tickets.add('fresh')
                peer.sendall(b'OK');self.assertEqual(client.recv(2),b'OK')
            press()
            c.path.write_bytes(b'broken')
            c=boot()
            self.assertTrue(b.closed())

    def test_keyboard(self):
        ed=keyboard_ui.Editor('Тест',False)
        allkeys=set()
        for mode in keyboard_ui.ROWS:
            ed.mode=mode
            _,buttons=ed.frame(font)
            for i,(tag,(x,y,u,v)) in enumerate(buttons):
                if len(tag)==1:allkeys.add(tag)
                self.assertTrue(0<=x<u<320 and 0<=y<v<172)
                for _,(l,m,r,b) in buttons[i+1:]:
                    self.assertTrue(u<l or r<x or v<m or b<y)
        self.assertFalse(set(string.ascii_lowercase+string.digits+string.punctuation+' '+'ё'+''.join(chr(i) for i in range(1072,1104)))-allkeys)
        for k in ('a','b','left','я','erase','c','right','z'):ed.change(k,1)
        self.assertEqual(ed.value,'acbz')
        ed.change('upper',3);ed.change('upper',3.3)
        self.assertEqual(ed.shift,2)
        for _ in range(145):ed.change('x',5)
        self.assertEqual(len(ed.value),128)
        self.assertEqual(keyboard_ui.Editor('ПИН',True,'1234').frame(font,'1')[0].tobytes(),
                         keyboard_ui.Editor('ПИН',True,'9876').frame(font,'9')[0].tobytes())

    def test_events(self):
        d=desk.Desk()
        for i in range(2000):
            d.emit('mouse','MCP',None,1+i*.001)
        self.assertEqual(len(d.queue),1)
        d.update(None,None,None,3,passive=True)
        self.assertIsNone(d.card)
        d.update(None,None,None,3)
        self.assertEqual(d.buttons(),[])
        d.update(None,None,None,6)
        self.assertIsNone(d.card)
        d.emit('keys','Alex','id',7)
        d.update(None,None,None,7)
        self.assertEqual([x[0] for x in d.buttons()],['account'])
        self.assertEqual(d.pick('account'),('profile','id'))
        ui=Mock()
        with patch.object(loop,'read_session',return_value=({'id':'other','role':'owner'},'active')), patch.object(loop,'owner_profile') as owner:
            loop.open_profile(None,'id',None,None,None,ui)
            owner.assert_not_called()
        for j in range(3000):d.emit('keys','A',str(j),8)
        d.update(None,None,None,8,passive=True)
        self.assertLessEqual(len(d.queue),16)
        self.assertLessEqual(len(d.throttle),64)
        self.assertFalse(d.urgent())
        d.update(types.SimpleNamespace(id=1),None,None,8,passive=True)
        self.assertTrue(d.urgent())
        self.assertEqual(d.pick('show'),0)
        for mode in ('blocked','restored','fault'):
            d.emit(mode,'MCP',None,10)
            self.assertNotIn((6,(mode,None)),d.queue)

    def test_device_class(self):
        import motion
        for code in ('pair','connect','disconnect'):
            icon=lambda kind,code=code:motion.glyph(code,9,kind).tobytes()
            self.assertEqual(icon('usb'),icon('windows'))
            self.assertEqual(len({icon('phone'),icon('windows'),icon('')}),3)
        d=desk.Desk()
        for seq,kind in enumerate(('phone','windows'),1):
            # The label is deliberately identical. Only the authoritative type matters.
            d.device_request=str(seq)
            d.request_kind=kind
            d.request_name='Z13'
            d.update(None,None,None,10*seq)
            self.assertEqual(d.card[1][-1],kind)
            with patch.object(activity,'render') as render:
                d.paint(-1)
                self.assertEqual(render.call_args.kwargs['device_kind'],kind)
            d.pick('show')
            d.last_event=seq-1
            d.note_activity(dict(events=[dict(seq=seq,name='Z13',device='id',action='create',kind=kind)]),seq*10)
            self.assertEqual(d.queue[(4,'id')][0][-1],kind)

    def test_burst_timing(self):
        d=desk.Desk()
        changes=[]
        for i in range(12000):
            t=i*.001
            d.emit(('mouse','keys','click','view','shot','screen')[i%6],'MCP',None,t)
            if i==10:d.emit('denied','MCP',None,t)
            if i%50:continue
            before=d.card
            d.update(None,None,None,t)
            if d.card and before!=d.card:changes.append((t,d.card[1][1]))
            self.assertLessEqual(len(d.queue),7)
        self.assertGreaterEqual(len(changes),3)
        self.assertEqual(changes[1][1],'denied')
        self.assertTrue(all(b[0]-a[0]>=(desk.MIN_READ if a[1] in desk.STREAM or
                            (a[1] in desk.SHORTENABLE and b[1] in desk.STREAM) else desk.NOTICE_TIME)-.001
                            for a,b in zip(changes,changes[1:])),changes)
        self.assertLessEqual(changes[1][0],1.25)
        old=d.card
        d.update(types.SimpleNamespace(id=1),None,None,12.01)
        self.assertTrue(d.urgent())
        self.assertNotEqual(old,d.card)
        d=desk.Desk()
        d.emit('shot','MCP',None,1)
        d.update(None,None,None,6.99)
        self.assertIsNone(d.card)
        d.emit('archive','MCP',None,1)
        d.update(None,None,None,6.99)
        self.assertGreater(d.card[2],9.5)

    def test_latest_input_and_actor(self):
        d=desk.Desk()
        d.emit('mouse','MCP',None,0)
        d.schedule(0)
        d.emit('keys','MCP',None,.2)
        d.emit('shot','MCP',None,.3)
        d.web_events({'activity':[(.1,'mouse','user1','Имя')]},None,.3)
        self.assertEqual(len(d.queue),2)
        d.schedule(desk.MIN_READ)
        self.assertEqual(d.card[1][1],'keys')
        d.schedule(2*desk.MIN_READ)
        self.assertEqual(d.card[1][1],'keys')
        self.assertFalse(d.queue)
        d.emit('keys','MCP',None,3.8)
        d.schedule(4.5)
        self.assertEqual(d.started_notice,desk.MIN_READ)
        d.schedule(5.5)
        self.assertIsNone(d.card)
        d.transfers=[dict(device=1,who='Имя',uid=2,path='dir/f',lcd_ref='user1')]
        d.present_transfer(2)
        self.assertEqual(d.buttons(),[('account',activity.pill(font,'Имя',225,26)[2])])
        self.assertEqual(d.pick('account'),('profile','user1'))

    def test_first_wakeup(self):
        import home_loop
        nav=Mock(fds=[19])
        nav.read.return_value=(['touch'],[1])
        touch=Mock(fd=20)
        feed=Mock(socket=21)
        with patch.object(home_loop.select,'select',return_value=([21],[],[])) as wait:
            self.assertEqual(home_loop.read_home(nav,touch,.6,feed),([],[]))
            feed.drain.assert_called_once()
            nav.read.assert_not_called()
            wait.return_value=([21,20,19],[],[])
            self.assertEqual(home_loop.read_home(nav,touch,.6,feed),(['touch'],[1]))
            nav.read.assert_called_once_with(touch,0)

    def test_large_icons_and_cycles(self):
        for code,title in activity.LABELS.items():
            if code in ('blocked','restored','fault'):continue
            size,rows=activity.title_lines(font,activity.VERBS.get(code,title))
            self.assertTrue(all(font(size,True).getlength(s)<=154 for s in rows),code)
            icon=lambda t,code=code:activity.animated_icon(code,t,'',150)
            cycle=activity.PERIOD.get(code,2.) if code in activity.CONTINUOUS else (2. if code in ('open','out','shutdown','reset','force','off') else 1.8)
            self.assertEqual(icon(0).size,(150,150))
            self.assertEqual(icon(.001),icon(cycle+.001),code)
            self.assertGreater(len({icon(cycle+i*.13).tobytes() for i in range(13)}),1,code)

    def test_scanlines(self):
        import hardware
        output=hardware.Framebuffer.__new__(hardware.Framebuffer)
        for bits in (16,32):
            for padding in (0,12):
                stride=172*(bits//8)+padding
                output.metadata=dict(line_length=stride,bpp=bits)
                output.memory=bytearray([39])*(320*stride)
                for code in ('mouse','keys','click','power','pair','connect','shot','view'):
                    old,new=[activity.render(font,code,'Test',t) for t in (0,.71)]
                    output.show(old)
                    output.show_icon(new)
                    raw=hardware.encode_physical(new,bits)
                    size=stride-padding
                    expected=b''.join(raw[i:i+size]+bytes([39])*padding for i in range(0,len(raw),size))
                    self.assertTrue(output.memory==expected,(code,bits,padding))
                    output.show(old)
                    output.show_icon(new,old)
                    self.assertTrue(output.memory==expected,(code,bits,padding,'dirty'))
        output.memory=None

    def test_dissolve(self):
        from PIL import Image
        f=activity.Dissolve()
        old=Image.new('RGB',(320,172),(255,0,0))
        new=Image.new('RGB',(320,172),(0,255,0))
        f.frame(old,0,False)
        values=[f.frame(new,i/24,True if i==0 else None).getpixel((0,0)) for i in range(7)]
        self.assertTrue(all(sum(p)>=254 for p in values))
        self.assertEqual(sorted(values,reverse=True),values)
        self.assertIsNone(f.source)
        self.assertIs(f.frame(old,1,False),old)
        self.assertIs(f.frame(old,1.3,None),old)
        activity._still.cache_clear()
        frames=[activity.render(font,'keys','MCP',i/24) for i in range(24)]
        self.assertEqual(activity._still.cache_info().misses,1)
        self.assertGreater(len({im.tobytes() for im in frames}),1)

    def test_dispatch_filter(self):
        # Exercise only the pure dispatch mapping, no import of the installed broker.
        src=(ROOT.parents[1]/'server/mcp_extra.py').read_text(encoding='utf8')
        tree=ast.parse(src[src.index('LCD_ACTIONS ='):src.index('class MCPHandler')])
        sender=Mock()
        module=Mock()
        module.socket.return_value.__enter__=Mock(return_value=sender)
        module.socket.return_value.__exit__=Mock(return_value=False)
        scope=dict(time=time,socket=module)
        exec(compile(tree,'lcd_notify','exec'),scope)
        self.assertEqual(len(scope['LCD_ACTIONS']),48)
        for name,code in scope['LCD_ACTIONS'].items():
            scope['_LCD_LAST'].clear();sender.reset_mock()
            scope['lcd_notify'](name,200,{'result':{'structuredContent':{'text':'should-never-appear'}}})
            if code in ('silent','verify_unlock'):
                sender.sendto.assert_not_called();continue
            self.assertIn(code,activity.MCP)
            msg,addr=sender.sendto.call_args.args
            self.assertEqual(msg.split(b':')[0].decode(),code)
            self.assertIsInstance(float(msg.split(b':')[1]),float)
            self.assertEqual(addr,'\0tid.lcd.activity.v1')
            sender.setblocking.assert_called_with(False)
        sender.reset_mock()
        for name in ('pc_unlock','garbage'):
            scope['lcd_notify'](name,403,{'error':{}})
        sender.sendto.assert_not_called()
        scope['lcd_notify']('pc_unlock_result',200,{'result':{'structuredContent':dict(state='succeeded',code='verified_unlocked',verified=True)}})
        self.assertTrue(sender.sendto.call_args.args[0].startswith(b'open:'))
        sender.sendto.side_effect=BlockingIOError
        scope['lcd_notify']('click_mouse',200,{'result':{}})

    def test_icon_inventory(self):
        import hashlib,motion
        sequences={}
        posters={}
        self.assertFalse((set(activity.LOCAL_ICONS.values())|activity.CONTINUOUS)-activity.LABELS.keys())
        for code in activity.LABELS:
            digest=hashlib.sha256()
            states=set()
            link=code in ('blocked','restored','fault')
            for n in range(48):
                tile=(motion.link_icon if link else motion.glyph)(code,n)
                self.assertEqual(tile.size,(144,144) if link else (82,82))
                raw=tile.tobytes()
                digest.update(raw)
                states.add(hashlib.sha256(raw).digest())
                if link:
                    # Keep a clean margin around the entire cable throughout its travel.
                    bbox=tile.convert('L').point(lambda b:255 if b>40 else 0).getbbox()
                    self.assertTrue(bbox and min(bbox[0],bbox[1],tile.width-bbox[2],tile.height-bbox[3])>0,(code,n,bbox))
                if n==34:
                    self.assertNotIn(hashlib.sha256(raw).digest(),posters,code)
                    posters[hashlib.sha256(raw).digest()]=code
            self.assertGreater(len(states),1,code)
            self.assertNotIn(digest.digest(),sequences,code)
            sequences[digest.digest()]=code

    def test_socket_is_fixed(self):
        import motion
        views,leds=motion._link_parts()
        tiles=[]
        for i in range(25):
            x,y=i%5*144,i//5*144
            area=(x,y,x+144,y+144)
            tiles.append(views.crop(area))
            # The indicators and the upper and right walls must not move,
            # even during insertion. Only the plug occludes the aperture.
            self.assertEqual(leds.crop(area).tobytes(),leds.crop((0,0,144,144)).tobytes())
            for wall in ((45,0,144,44),(101,0,144,80)):
                self.assertEqual(tiles[-1].crop(wall).tobytes(),tiles[0].crop(wall).tobytes())
        self.assertEqual(len({tile.tobytes() for tile in tiles}),25)
        # When disconnected the cable tip is at the lower left.
        corners=[tile.crop((0,96,60,144)).getbbox() for tile in tiles]
        self.assertLess(corners[-1][0],corners[0][0])
        self.assertGreater(corners[-1][3],corners[0][3])
        self.assertEqual(activity.LABELS['blocked'],activity.LABELS['fault'])
        self.assertIn('заблокирован',activity.LABELS['blocked'])
        self.assertIn('восстановлен',activity.LABELS['restored'])

    def test_isolation_border(self):
        for mode in ('blocked','fault','restored'):
            for frame in range(72):
                im=activity.isolation(font,mode,frame/24)
                for x,y in ((2,86),(317,86),(160,2),(160,169)):
                    r,g,b=im.getpixel((x,y))
                    if mode=='restored':
                        self.assertTrue(g>147 and g>2*r and g>b+35,(mode,frame,x,y))
                    else:
                        self.assertTrue(r>162 and r>2*max(g,b),(mode,frame,x,y))
                accent=(120,232,166) if mode=='restored' else (255,133,130)
                title=im.crop((134,74,304,114))
                self.assertGreater(sum(n for n,c in title.getcolors(10000) if c==accent),30)
            # The LED may change during the hold. The plug must not drift back.
            end=activity.isolation(font,mode,1)
            stable=activity.isolation(font,mode,2.5)
            self.assertEqual(end.crop((17,115,98,148)).tobytes(),
                             stable.crop((17,115,98,148)).tobytes())

    def test_render(self):
        self.assertFalse((activity.WEB|activity.MCP|set(activity.HISTORY.values())|set(activity.STORAGE.values())|set(activity.DEVICE.values()))-activity.LABELS.keys())
        for code in activity.LABELS:
            frames=[activity.render(font,code,'MCP',t) for t in (0,.4,1.3)]
            self.assertTrue(all(f.size==(320,172) for f in frames))
            self.assertGreater(len({f.tobytes() for f in frames}),1,code)
        for i in range(48):
            self.assertEqual(activity.isolation(font,'blocked',i/24).size,(320,172))
        self.assertEqual(activity.isolation(font,'blocked',2).tobytes(),activity.isolation(font,'blocked',3).tobytes())

if __name__=='__main__':unittest.main(verbosity=2)

