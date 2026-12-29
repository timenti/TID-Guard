from test_r25 import ut,temp,b,p,Mock,patch,w,lcd,u,NS,time,N,t,wp,vg
import net_scope as ns,radio
from controls import Controls
from PIL import ImageChops
PHONE=b'iPhone'
HOME=b'Home'
ALLOW=ns.token(PHONE)
class Permissions(ut.TestCase):
    def setUp(self):
        scope=patch.object(ns,'FILE',temp(self)/'scope.json')
        scope.start();self.addCleanup(scope.stop)
        self.go=lambda:True
    def test_persistence(self):
        self.assertEqual(ns.read(),ns.OFF)
        ns.set_network(PHONE,True,self.go)
        self.assertEqual(ns.effective('always',ALLOW),'off')
        ns.toggle_master(self.go)
        self.assertEqual(ns.effective('auto',ALLOW),'auto')
        self.assertNotIn(PHONE,ns.FILE.read_bytes())
        self.assertEqual(ns.effective('always',ns.token(HOME)),'off')
        ns.toggle_master(self.go)
        self.assertEqual(ns.effective('auto',ALLOW),'off')
        self.assertIn(ALLOW,ns.read()[1])
        ns.toggle_master(self.go)
        self.assertEqual(ns.effective('always',ALLOW),'always')
        with patch.object(w,'permitted',return_value=True):lcd.forget(PHONE)
        self.assertNotIn(ALLOW,ns.read()[1])
    def test_invalid(self):
        for raw in [b'[]',b'{}',b'{"master":"true","nets":[]}',b'{"master":true,"nets":["ABC"]}',b'\xff']:
            ns.FILE.write_bytes(raw)
            self.assertEqual(ns.read(),ns.OFF)
        ns.FILE.unlink()
        with self.assertRaises(PermissionError):ns.toggle_master(Mock(side_effect=[True,False]))
        self.assertFalse(ns.FILE.exists())
    def test_policy_matrix(self):
        for master in (False,True):
            for enabled in (False,True):
                for identity in (ALLOW,ns.token(HOME),None):
                    for mode in ('auto','always','off'):
                        nets={ALLOW} if enabled else set()
                        expected=mode if master and enabled and identity==ALLOW else 'off'
                        self.assertEqual(ns.effective(mode,identity,(master,nets)),expected)
    def test_saved(self):
        saved={b'2':(PHONE,False),b'3':(HOME,True),b'4':(PHONE,True)}
        self.assertEqual(ns.ordered(saved,HOME,(True,{ALLOW})),[PHONE,HOME])
    def test_identity(self):
        text='default via 192.168.3.1 dev wlan0'
        with patch.object(radio,'MARK',Mock(exists=lambda:False)),patch.object(radio.Wifi,'current',return_value=(PHONE,{b'id':b'0'})),patch.object(radio.Wifi,'profiles',return_value={b'0':(PHONE,True)}) as profiles:
            self.assertEqual(b.identity(text),ALLOW)
            self.assertIsNone(b.identity(text.replace('wlan0','eth0')))
            self.assertIsNone(b.identity(text+'\ndefault dev eth0'))
            profiles.return_value={b'0':(HOME,True)}
            self.assertIsNone(b.identity(text))
        with self.assertRaises(OSError):radio.Wifi().ask(b'SAVE_CONFIG')
    def test_touch_panel(self):
        active=PHONE
        radio=Mock()
        radio.current.return_value=(active,{})
        radio.profiles.return_value={b'0':(active,True),b'1':(HOME,False),b'2':(b'Office',False),b'3':(b'Travel',False)}
        nav=Controls()
        now=[0.]
        ns.toggle_master(self.go)
        events=iter([(272,62),(250,140,64),(260,143),(25,20)])
        def step(*args):
            if nav.navigation.next is not None:
                now[0]+=args[-1]+.00001
                return [],[]
            now[0]+=.09
            e=next(events)
            return [('down',e[0],e[1],now[0]),('up',e[0],e[-1],now[0])],[]
        nav.read=step
        with patch.object(w,'Wifi',return_value=radio),patch.object(w,'permitted',return_value=True),patch.object(time,'monotonic',lambda:now[0]):
            lcd.show(nav,Mock(),Mock(),u)
        self.assertEqual(ns.read(),(True,{ALLOW,ns.token(b'Travel')}))
    def test_wheel(self):
        nav=Controls()
        seq=iter([1]*3+['click',1,'click'])
        now=[0.]
        def step(*args):
            now[0]+=.09
            return [],[next(seq)]
        nav.read=step
        radio=Mock()
        radio.current.return_value=(PHONE,{})
        radio.profiles.return_value={b'0':(PHONE,True),b'1':(HOME,False),b'2':(b'Office',False)}
        with patch.object(w,'Wifi',return_value=radio),patch.object(w,'permitted',return_value=True),patch.object(time,'monotonic',lambda:now[0]):
            with patch.object(wp,'networks') as opened:
                lcd.show(nav,Mock(),Mock(),u)
        self.assertEqual(opened.call_args.kwargs['target'],b'Office')
        self.assertNotIn(ns.token(b'Office'),ns.read()[1])
    def test_no_caption(self):
        im1=lcd.status_page(u,[PHONE],settings=(True,{ALLOW}))[0]
        im2=lcd.status_page(u,[PHONE],settings=(False,{ALLOW}))[0]
        self.assertIsNone(ImageChops.difference(im1,im2).crop((0,0,254,41)).getbbox())
        self.assertIsNone(ImageChops.difference(im1,im2).crop(t.TOGGLE).getbbox())
        self.assertIsNotNone(ImageChops.difference(im1,im2).crop((251,47,303,76)).getbbox())
    def test_card_and_master_share(self):
        with patch.object(w,'permitted',return_value=True):
            ns.toggle_master(self.go)
            before=lcd.network_page(u,'iPhone','10.1.1.1',False,('ok','ok'),0)[0]
            a=lcd.status_page(u,[PHONE])[0]
            lcd.switch_network(PHONE)
            after=lcd.network_page(u,'iPhone','10.1.1.1',False,('ok','ok'),0)[0]
            self.assertNotEqual(a.tobytes(),lcd.status_page(u,[PHONE])[0].tobytes())
            self.assertGreaterEqual(ImageChops.difference(before,after).getbbox()[1],127)
            lcd.switch_network(PHONE)
            self.assertEqual(a.tobytes(),lcd.status_page(u,[PHONE])[0].tobytes())
    def test_disconnect_master(self):
        ns.toggle_master(self.go)
        ns.set_network(PHONE,True,self.go)
        rec=dict(mode='always',revision='01',nodes=N)
        live=NS(candidate=lambda:rec,permit=lambda:True)
        tunnel=Mock(active=set(),process=None,ready=lambda:True)
        tunnel.stop.side_effect=lambda:tunnel.active.clear()
        tunnel.reconcile.side_effect=lambda want,*rest:setattr(tunnel,'active',set(want))
        use=[ALLOW]
        loop=b.Loop(live,tunnel,Mock(),lambda:(1,0,use[0]),lambda _: (True,True))
        with patch.object(b,'boundary',return_value=0),patch('registration.registered_since',return_value=True):
            loop.tick(1)
            self.assertEqual(tunnel.active,{0,1})
            ns.toggle_master(self.go)
            loop.tick(2)
            self.assertFalse(tunnel.active)
            ns.toggle_master(self.go)
            loop.tick(3)
            self.assertEqual(tunnel.active,{0,1})
            use[0]=ns.token(HOME)
            loop.tick(4)
            self.assertFalse(tunnel.active)
    def test_no_guard_override(self):
        self.assertEqual(vg.public_result(dict(master=True,nets=[ALLOW],route='direct',count=1,revision='a'*32,mode='always')),
                         dict(route='direct',count=1,revision='a'*32,mode='always'))
        m=p.Manager(p.Vault(temp(self)/'sealed',bytes(32)),lambda _:True,self.go)
        self.assertEqual(m.apply(dict(action='mode',mode='auto',master='1',revision=m.info()['revision'])),{'error':'invalid'})

