"""Isolated staging. No connection to the appliance or external network."""
import os,sys,types,unittest as ut,tempfile,json,time,secrets,base64,socket,struct
from pathlib import Path
from unittest.mock import patch,AsyncMock,Mock
from types import SimpleNamespace as NS
from stage import GUARD,build
_TMP=tempfile.TemporaryDirectory()
C=build(Path(_TMP.name))
sys.path[:0]=[str(C/'lib'),str(C),str(GUARD),str(C/'panel'),str(C/'panel/apps/Guard'),str(GUARD/'panel'),str(GUARD/'panel/apps/Guard')]
if os.name=='nt':sys.modules.setdefault('fcntl',NS())
import guard_gateway as g,guard_auth as auth,vpn_guard as vg
import portable as p,broker as b,transport as tr,subscriptions as sub
import wifi_panel as wp,preferences as pref,tid_ui as t,home25,lcd_route as lcd
from test_r24 import w,u
# The R24 font fixture prepends the legacy panel to sys.path. Always use
# staged controls, even when catalogue tests import them before test_engine.
sys.path[:0]=[str(C/'panel'),str(C/'panel/apps/Guard')]
from PIL import ImageChops
from cryptography.exceptions import InvalidTag
URL='https://sub.example.com/fixture?q='+secrets.token_hex(12)
NODE='vless://00000000-0000-4000-8000-000000000001@93.184.216.34:443?security=tls&sni=sample.example.com'
N=[sub.outbound(NODE)]
def temp(case):
    d=tempfile.TemporaryDirectory()
    case.addCleanup(d.cleanup)
    return Path(d.name).resolve()
class Panel(ut.TestCase):
    def test_candidate(self):
        for mod in (g,vg,p,b,tr,sub,t,wp,pref,lcd,home25):
            self.assertIn(C,Path(mod.__file__).parents)
        for f in C.rglob('*.py'):compile(f.read_text('utf8'),str(f),'exec')
        self.assertIn("HOME_ACTIONS=('2','devices','accounts','settings')",(C/'panel/main.py').read_text('utf8'))
        self.assertEqual(len(t.RECT),4)
    def test_settings(self):
        for result in ('wifi','vpn','back'):
            with patch.object(pref,'choose_row',return_value=result) as pick,patch.object(pref,'level',return_value=75),patch.object(w.Wifi,'home',return_value=('Home',3)):
                self.assertEqual(pref.settings(None,None,None,u,pref.DEFAULT),None if result=='back' else result)
                self.assertEqual([x[0] for x in pick.call_args.args[5]],['wifi','vpn','screen','motion','time','security','log'])
    def test_clock_priority_and_recovery(self):
        from clockface import clock,layout
        cfg=dict(pref.DEFAULT)
        feed=Mock()
        feed.read_result.return_value={}
        b=pref.NoticeBook(cfg,feed)
        with patch.object(pref,'PATH',temp(self)/'prefs'),patch.object(pref,'_health',NS(offline=False,trouble=False)):
            self.assertIsNone(b.slot())
            b.refresh(('probe','auto','wait'))
            self.assertIsNone(b.slot())
            b.refresh(('lost','auto','fault'))
            feed.read_result.return_value=dict(state='available',tag='v999.0.10')
            pref._health.trouble=True
            b.refresh(('switch','auto','wait'))
            self.assertEqual((b.slot(),b.mark('updates'),b.mark('time')),('network','new','error'))
            b.ack('wifi')
            self.assertEqual(b.slot(),'network')
            b.refresh(('failed','always','fault'))
            self.assertEqual((b.slot(),b.mark('wifi'),b.mark('vpn')),('vpn',None,'error'))
            b.refresh(('vpn','always','ok'))
            self.assertEqual(b.slot(),'time')
            pref._health.trouble=False
            b.refresh(('direct','off','ok'))
            self.assertEqual(b.slot(),'info')
            pos={}
            b.locate(pos)
            self.assertGreater(pos['Настройки'],0)
            self.assertNotIn('seen',cfg)
            b.ack('updates')
            self.assertIsNone(b.slot())
            b=pref.NoticeBook(pref.load(),feed)
            b.refresh(('direct','off','ok'))
            self.assertIsNone(b.slot())
            feed.read_result.return_value=dict(state='available',tag='v999.0.11')
            b.refresh(('direct','off','ok'))
            self.assertEqual(b.slot(),'info')
            feed.read_result.return_value=dict(state='current')
            b.refresh(('direct','off','ok'))
            self.assertIsNone(b.slot())
        for a,b in ((0,0),(2,0),(0,1),(3,5)):
            seen=set()
            for mark in ('network','vpn','time','error','info'):
                rects=layout(a,b,mark)
                self.assertEqual(len(rects),3)
                x,width=rects[-1]
                self.assertEqual(width,30)
                self.assertLessEqual(x+width,320)
                icon=clock(30000000,a,b,mark).crop((x,5,x+width,35))
                self.assertEqual(any(r>220 and g<120 for r,g,_ in icon.get_flattened_data()),mark!='info')
                seen.add(icon.tobytes())
            self.assertEqual(len(seen),5)
    def test_dots_follow_child_and_do_not_create_wheel_targets(self):
        cfg=dict(pref.DEFAULT)
        b=pref.NoticeBook(cfg)
        b.offer('storage','v1')
        b.offer('motion','v2')
        with patch.object(pref,'PATH',temp(self)/'prefs'):
            self.assertEqual(b.mark('security'),'new')
            b.ack('security')
            self.assertEqual(b.mark('security'),'new')
            args=(u,'Безопасность',pref.SECURITY,0,None,'',None,True)
            clean,taps=t.rows(*args)
            marked,targets=b.paint(*args)
            self.assertEqual(taps,targets)
            bounds=ImageChops.difference(marked,clean).getbbox()
            _,top,_,end=dict(taps)['storage']
            self.assertTrue(top<=bounds[1]<bounds[3]<=end)
            b.ack('storage')
            self.assertIsNone(b.mark('security'))
            self.assertEqual(b.mark('motion'),'new')
            b.fault('storage',True)
            b.ack('storage')
            self.assertEqual(b.mark('security'),'error')
            b.fault('storage',False)
            self.assertIsNone(b.mark('security'))
            self.assertEqual(b.slot(),'info')
    def test_notice_tap_opens_settings_without_consuming_the_event(self):
        cfg=dict(pref.DEFAULT)
        b=pref.NoticeBook(cfg)
        b.offer('wifi','test-1')
        with patch.object(pref,'PATH',temp(self)/'prefs'),patch.object(pref,'level',return_value=60),patch.object(w.Wifi,'home',return_value=('Lab',3)),patch.object(pref,'choose_row',side_effect=['back','wifi']):
            pref.settings(None,None,None,u,cfg,{},b)
            self.assertEqual(b.mark('wifi'),'new')
            self.assertEqual(pref.settings(None,None,None,u,cfg,{},b),'wifi')
            self.assertIsNone(b.mark('wifi'))
    def test_clock_motion_preserves_edges_and_updates_counts(self):
        import clockface as cf
        from itertools import product
        minute=30000000
        states=list(product((0,1),(0,2),(None,'network','info')))
        m=cf.ClockMotion()
        for old,new in product(states,repeat=2):
            m.begin(old,new,0.)
            self.assertEqual(m.render(minute,new,0.),cf.clock(minute,*old))
            self.assertEqual(m.render(minute,new,cf.DURATION),cf.clock(minute,*new))
            self.assertIsNone(m.old)
        for old,new in [((0,0,None),(1,0,None)),((0,0,None),(0,2,None)),
                        ((1,1,None),(3,12,None)),((2,12,'info'),(2,12,'vpn'))]:
            m.begin(old,new,0.)
            samples=[]
            for n in range(17):
                frame=m.render(minute,new,cf.DURATION*n/16)
                self.assertEqual(frame.size,(320,172))
                samples.append(frame.crop((0,0,320,35)).tobytes())
                if not any(old):
                    rect=frame.crop((0,0,320,23)).getbbox()
                    if rect:
                        self.assertEqual(frame.getpixel((rect[0],rect[1])),(0,0,0))
            self.assertGreater(len(set(samples)),8)

    def test_update_confirmation_rejects_tap_and_short_drag(self):
        import touch_ui
        for distance,expected in [(0,'back'),(94,'back'),(212,'slide')]:
            gesture=NS(armed=0.,press=None)
            for kind,x,at in [('down',54,1.),('move',54+distance//2,1.2),('move',54+distance,1.45),('up',54+distance,1.5)]:
                result=touch_ui.swipe(gesture,(kind,x,107,at),at)
            self.assertEqual(result,expected)

    def test_badges(self):
        base=t.launcher(u.face,-1,(1,3,2))
        for i,(l,y,r,bm) in enumerate(t.RECT):
            x0,y0,x1,y1=ImageChops.difference(t.launcher(u.face,i,(1,3,2)),base).getbbox()
            self.assertTrue(l<=x0<x1<=r+1 and y<=y0<y1<=bm+1)
        for n in (0,1,10,99,100,None):
            self.assertEqual(t.launcher(u.face,3,(n,n,n)).size,(320,172))
        symbols=[]
        for flag in ('ok','wait','fault'):
            a=home25.Indicator()
            a.update(0,lambda flag=flag:('direct','auto',flag),True)
            im=a.paint(base.copy());symbols.append(im.tobytes())
            bounds=ImageChops.difference(im,base).getbbox()
            if flag=='ok':self.assertIsNone(bounds)
            else:
                x,y,r,bm=bounds
                self.assertTrue(286<=x<r<=308 and 95<=y<bm<=117)
            self.assertEqual(flag=='fault',any(px[0]>210 and px[1]<105 for px in im.get_flattened_data()))
        self.assertEqual(len(set(symbols)),3)
    def test_animation(self):
        read=Mock(return_value=('probe','auto','wait'))
        a=home25.Indicator()
        icons=set()
        for i in range(160):
            a.update(i/160,read,True)
            icons.add(home25.badge(*a.visible).tobytes())
        self.assertEqual(len(icons),60)
        self.assertLessEqual(read.call_count,3)
        a.update(1.7,read,False)
        self.assertFalse(a.update(2.1,read,False))
    def test_stale(self):
        root=temp(self)
        with patch.object(lcd,'FILE',root/'status'),patch.object(lcd,'BOUNDARY',root/'change'),patch.object(lcd,'_boundary',0):
            for bad in ['bad','wrong auto ok 1','vpn hacked ok 1','vpn auto xxx 1','vpn auto ok bad']:
                lcd.FILE.write_text(bad)
                self.assertEqual(lcd.read_route()[2],'wait')
            lcd.FILE.write_text('vpn auto ok 0 3')
            self.assertEqual(lcd.read_route()[2],'ok')
            lcd.changed(123)
            self.assertEqual(lcd.read_route()[2],'wait')
            lcd.FILE.write_text('vpn auto fault 123 3')
            self.assertEqual(lcd.read_route()[2],'fault')
            os.utime(lcd.FILE,(0,0))
            self.assertEqual(lcd.read_route()[2],'wait')
    def test_lcd(self):
        for state in lcd.STATES:
            for mode in lcd.MODES:
                with patch.object(lcd,'summary',return_value=(state,mode)):
                    im,buttons=lcd.status_page(u)
                    self.assertEqual(im.size,(320,172))
                    self.assertEqual(buttons,[('back',t.BACK)])
    def test_grouped_viewport(self):
        for pos,split in enumerate((None,2,1,None,2)):
            im,buttons=lcd.network_page(u,'Test','192.168.50.9',True,('ok','ok'),pos)
            self.assertEqual(im.size,(320,172))
            self.assertEqual([x[0] for x in buttons],['back',*lcd.ROWS[pos:pos+3]])
            for i,(key,(x,y,r,bm)) in enumerate(buttons[1:]):
                self.assertTrue(bm-y>=39 and bm<172 and r<320)
                if i==split:
                    gap=im.crop((4,buttons[i][1][3]+1,308,y))
                    self.assertEqual(gap.height,9)
                    self.assertIsNone(gap.getbbox())
        self.assertEqual(lcd.ROWS,('address','auto','vpn_permission','vpn','site','mcp','forget'))
    def test_network_touch(self):
        from controls import Controls
        live=Mock()
        live.values.return_value=('ok','ok')
        for seq,expected in (([1,1,'click'],'auto'),([1]*7+['click'],'forget'),([1]*3+['click'],'vpn_permission'),(['tap'],'auto'),(['swipe']*4+['bottom'],'forget'),
                             (['swipe']*4+['back'],'back'),(['swipe','down','tap'],'auto')):
            nav=Controls()
            seq=iter(seq)
            now=[0.]
            def step(*args,nav=nav,now=now,seq=seq):
                if nav.navigation.next is not None:
                    now[0]+=args[-1]+.00001
                    return [],[]
                now[0]+=.09
                item=next(seq)
                if item in ('swipe','down','tap','bottom','back'):
                    x,y,end={'swipe':(85,139,62),'down':(85,58,140),'bottom':(140,148,148),'tap':(280,105,105),'back':(25,20,20)}[item]
                    return [('down',x,y,now[0]),('up',x,end,now[0])],[]
                return [],[item]
            nav.read=step
            pos={}
            with patch.object(time,'monotonic',lambda now=now:now[0]):
                result=lcd.choose_network(nav,Mock(),Mock(),u,w.Network(b'MyNetwork',2,'WPA2',True),'192.168.50.9',True,live,pos)
            self.assertEqual(result,expected)
            if result=='forget':self.assertEqual(pos['MyNetwork'],4)
    def test_network_approval(self):
        net=w.Network(b'Demo',3,'WPA2',True)
        wifi=Mock()
        wifi.scan.return_value=[net];wifi.profiles.return_value={1:(net.raw,True)}
        wifi.results.return_value=[net]
        wifi.identify.return_value=(1,{b'ip_address':b'192.168.50.9'})
        live=Mock()
        for ok in (False,True):
            wifi.reset_mock()
            with patch.object(wp,'permitted',return_value=True),patch.object(wp,'MARK',NS(exists=lambda:False)),patch.object(wp,'valid_host',return_value=True),patch.object(wp,'progress',side_effect=lambda *v:v[-1]()),patch.object(wp,'choose_row',side_effect=[('info',net),'back']),patch.object(lcd,'choose_network',side_effect=['forget','back']),patch.object(wp,'confirm',return_value=ok) as confirm,patch.object(lcd,'forget') as clear,patch.object(wp.wifi_reconnect,'cancel'):
                wp._networks(None,None,None,u,wifi,live)
                confirm.assert_called_once()
                self.assertEqual(wifi.forget.call_count,int(ok))
                self.assertEqual(clear.call_count,int(ok))
                self.assertEqual(wifi.scan.call_count,1+int(ok))
                self.assertEqual(wifi.results.call_count,int(not ok))
class Data(ut.TestCase):
    def test_bad_urls(self):
        for url in ('http://sub.example.com','https://foo@example.com','https://[::1]/','https://192.168.50.9','https://127.0.0.1',
                    'https://0177.0.0.1/','https://2130706433/','https://local.lan','https://169.254.169.254','https://sub.example.com:8443/',
                    URL+'#x',URL+'\n',URL+'\\',URL+' '*12,'happ://crypto/x'):
            with self.assertRaises((ValueError,sub.Invalid)):sub.source(url)
    def test_mixed_dns(self):
        with patch.object(socket,'getaddrinfo',return_value=[(0,0,0,0,(ip,443)) for ip in ['93.184.216.34','10.0.0.2']]):
            with self.assertRaises(sub.Invalid):sub.resolve('sub.example.com')
    def test_formats(self):
        for body in (NODE.encode(),base64.b64encode((NODE+'\r\n'+NODE).encode()),json.dumps([NODE]).encode()):
            self.assertEqual(sub.parse(body),N)
        node={'protocol':'trojan','settings':{'servers':[{'address':'vpn.example.com','port':443,'password':'dummy'}]},'streamSettings':{'security':'tls'}}
        v=sub.parse(json.dumps({'inbounds':[{}],'dns':{'servers':['localhost']},'outbounds':[node]}).encode())
        self.assertEqual(set(v[0]),{'type','server','server_port','password','tls'})
        for suffix in ('&type=ws&path=%2Fa','&type=grpc&serviceName=a'):
            self.assertIn('transport',sub.outbound(NODE+suffix))
    def test_reject(self):
        for value in (NODE+'&allowInsecure=true',NODE+'&security=none',NODE+'&type=xhttp',NODE+'&type=ws&path=%2F%0A',NODE.replace('tls','none'),
                      NODE.replace('93.184.216.34','127.0.0.1'),'{"a":1,"a":2}','happ://crypto/not-supported'):
            with self.assertRaises((sub.Invalid,ValueError)):sub.parse(value.encode())
    def test_redirect(self):
        response=Mock(status=302)
        with patch('subscriptions.socket.socket') as sock,patch('subscriptions.ssl.create_default_context'),patch('subscriptions.http.client.HTTPResponse') as r:
            r.return_value.__enter__.return_value=response
            with self.assertRaises(sub.Invalid):sub.fetch('https://93.184.216.34/sub')
            self.assertEqual(sock.return_value.__enter__.return_value.connect.call_count,1)
    def test_engine(self):
        for group in (N,N+[sub.outbound('trojan://fake@93.184.216.34:443?sni=example.com')]):
            cfg=p.config(group)
            self.assertFalse(cfg['inbounds'][0]['auto_route'])
            self.assertTrue(p.check(Path(os.environ['TID_SB']),cfg))
    def setUp(self):
        self.open=True
        self.v=p.Vault(temp(self)/'vault',secrets.token_bytes(32))
        self.m=p.Manager(self.v,Mock(return_value=True),lambda:self.open,Mock(return_value=NODE.encode()))
    def req(self,**kw):
        return dict(dict(action='import',mode='auto',url=URL,revision=self.m.info()['revision']),**kw)
    def test_store(self):
        request=self.req()
        status=self.m.apply(request)
        self.assertEqual(status['count'],1)
        for s in (URL.encode(),N[0]['uuid'].encode()):
            self.assertNotIn(s,self.v.path.read_bytes())
            self.assertNotIn(s,json.dumps(status).encode())
        self.assertEqual(self.v.read(),self.m.data)
        self.assertEqual(self.m.apply(request),{'error':'stale'})
        self.m.fetch.assert_called_once()
        raw=self.v.path.read_bytes()
        self.v.path.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaises(InvalidTag):self.v.read()
    def test_refresh(self):
        self.m.apply(self.req())
        old=self.v.path.read_bytes()
        self.m.fetch.side_effect=TimeoutError()
        with patch('time.time',return_value=time.time()+21605):
            self.assertEqual(self.m.refresh(),{'error':'fetch'})
            self.assertIsNone(self.m.refresh())
        self.assertEqual(self.v.path.read_bytes(),old)
        self.m.fetch.side_effect=None
        self.m.validate.return_value=False
        self.assertEqual(self.m.apply(self.req()),{'error':'server'})
        self.assertEqual(self.v.path.read_bytes(),old)
    def test_denied_while_saving(self):
        def lock(_):self.open=False;return True
        self.m.validate.side_effect=lock
        self.assertEqual(self.m.apply(self.req()),dict(error='locked'))
        self.assertFalse(self.v.path.exists())
    def test_delete(self):
        self.m.apply(self.req())
        status=self.m.apply(dict(action='delete',mode='off',revision=self.m.info()['revision']))
        self.assertEqual(status['count'],0)
        self.assertEqual(self.v.read()['url'],'')

