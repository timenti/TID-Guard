"""Only fixtures, no network configuration or local probes."""
import unittest,os,sys,json,time,threading
from unittest.mock import patch,Mock
from types import SimpleNamespace
from pathlib import Path
from PIL import ImageChops
from test_r24 import w,wp,u,touch_ui
import wifi_check as c,wifi_status as s
from controls import Controls

ROUTE='wlan0 00000000 010AA8C0 0003 0 0 0 00000000 0 0 0\nwlan0 000A14AC 00000000 0001 0 0 0 F0FFFFFF 0 0 0'
class Checks(unittest.TestCase):
    def test_saved_first(self):
        rows=[w.Network(raw,s,'WPA2',raw==b'current') for raw,s in [(b'far',3),(b'near',1),(b'current',1),(b'Near',3)]]
        profile={b'2':(b'near',False),b'8':(b'missing',True),b'3':(b'near',False)}
        ordered,known=wp.grouped(rows,profile)
        self.assertEqual([n.raw for n in ordered],[b'current',b'near',b'far',b'Near'])
        self.assertEqual(wp.grouped(list(reversed(rows)),profile,ordered)[0],ordered)
        self.assertEqual(len(ordered),len(rows))
        self.assertNotIn(b'Near',known)
    def test_sections_and_hit_targets(self):
        for active in (False,True):
            for count in range(5):
                data=[w.Network(bytes([65+i]),2,'WPA3',active and i==0) for i in range(5)]
                known={r.raw for r in data[:count]}
                for pos in range(4):
                    with patch.object(wp,'label',wraps=wp.label) as draw:
                        im,btn=wp.listing(u,data,pos,known=known)
                    labels=[a.args[4] for a in draw.call_args_list]
                    flags={r.active or r.raw in known for r in data[pos:pos+2]}
                    self.assertEqual(labels.count('Известные сети'),int(True in flags))
                    self.assertEqual(labels.count('Другие сети'),int(False in flags))
                    self.assertEqual(len(btn),6)
                    for i,(k,(a,b,x,y)) in enumerate(btn[2:]):
                        self.assertEqual(k[1],data[pos+i//2])
                        self.assertTrue(61<=b<y<=170 and y-b>=42)
                        if i%2==0 and i:self.assertLess(btn[i][1][3],b)
    def test_back_and_caption_separate(self):
        for active in (False,True):
            rows=[w.Network(b'Long long long long long long',3,'WPA2',active),w.Network(b'guest',2,'WPA3')]
            with patch.object(wp,'label',wraps=wp.label) as draw:
                im,btn=wp.listing(u,rows,focus=0)
            for a in draw.call_args_list:
                d,face,x,y,txt,width=a.args[:6]
                if txt in ('Известные сети','Другие сети'):
                    box=d.textbbox((x,y-1),txt,font=face(15,True),anchor='lm')
                    self.assertGreaterEqual(box[1],42)
                    for key,(l,t,r,b) in btn:
                        self.assertTrue(box[3]<=t or box[1]>b)
                elif 'Long' in txt:
                    self.assertLessEqual(face(17,False).getlength(txt),width)
    def test_dial_reaches_every_row(self):
        data=[w.Network(bytes([65+i]),2,'WPA2',i==0) for i in range(6)]
        for target in range(12):
            t=[0.]
            nav=Controls()
            seq=iter([1]*(target+1)+['click'])
            def step(*args,t=t,seq=seq):
                t[0]+=.09
                return [],[next(seq)]
            nav.read=step
            def paint(ui,title,nets,pos,tool,empty,focus,compact):
                return wp.listing(ui,nets,pos,focus,known={b'B'})
            with patch.object(time,'monotonic',lambda t=t:t[0]):
                result=touch_ui.choose_row(nav,Mock(),Mock(),u,'Wi-Fi',data,painter=paint,compact=False,tool=('power','settings'))
            self.assertEqual(result,(('net','info')[target%2],data[target//2]))
    def test_pending_independent(self):
        f=s.Settling(0)
        self.assertEqual(f.update(('no','no'),0),c.EMPTY)
        self.assertEqual(f.update(('ok','no'),8),('ok','wait'))
        self.assertEqual(f.update(('ok','no'),29.9),('ok','wait'))
        self.assertEqual(f.update(('ok','no'),30),('ok','no'))
        self.assertEqual(f.update(('ok','ok'),31),('ok','ok'))
        self.assertEqual(f.update(('no','ok'),40),('wait','ok'))
        self.assertEqual(f.update(('ok','ok'),42),('ok','ok'))
        self.assertEqual(f.update(c.ERROR,45),c.ERROR)
    def test_pending_ticker(self):
        live=s.Live(None)
        with patch.object(time,'monotonic',return_value=1.):
            a=live.repaint(b'a')
            live.result=(0,b'b',0.,('ok','no'))
            b=live.repaint(b'b')
        with patch.object(time,'monotonic',return_value=2.):
            self.assertNotEqual(a,live.repaint(b'a'))
            self.assertEqual(b,live.repaint(b'b'))
    def test_mask(self):
        for addr in ('172.20.10.0','172.20.10.15','172.20.10.16','169.254.1.2','127.0.0.1','0.0.0.0',''):
            self.assertFalse(s.valid_host(addr,ROUTE),addr)
        self.assertTrue(s.valid_host('172.20.10.8',ROUTE))
        self.assertTrue(s.valid_host('172.20.10.0',ROUTE.replace('000A14AC','000014AC').replace('F0FFFFFF','0000FFFF')))
        self.assertFalse(s.valid_host('172.20.10.8',ROUTE.replace('wlan0','usb0')))
    def test_age(self):
        j={'component':'control-plane','status':'ok','details':{'last_success':'1970-01-01T00:01:40.023456789Z','consecutive_failures':0}}
        self.assertEqual(c.health(j,102,98),'ok')
        self.assertEqual(c.health(j,102,101),'wait')
        self.assertEqual(c.health(j,118,101),'no')
        self.assertEqual(c.health(j,118,0),'no')
        self.assertEqual(c.health(j,50,0),'unknown')
        j['details']['consecutive_failures']=1
        self.assertEqual(c.health(j,102,98),'no')
        self.assertEqual(c.health({},102,98),'unknown')
    def test_loopback_only(self):
        src=Path(c.__file__).read_text('utf8')
        for part in ('https://','http://','getaddrinfo','curl','gstatic','ya.ru','connecttest','Authorization'):
            self.assertNotIn(part,src)
        self.assertIn('IPAddressDeny=any',c.WORKER)
        self.assertIn('IPAddressAllow=localhost',c.WORKER)
        self.assertIn('DynamicUser=yes',c.WORKER)
        self.assertIn('NoNewPrivileges=yes',c.WORKER)
        self.assertIn('CapabilityBoundingSet=',c.WORKER)
    def test_refuse_unrelated_listeners(self):
        record=' 1: 0100007F:4F11 00000000:0000 0A 0 0 0 905 0 3\n'
        with patch.dict(sys.modules,{'pwd':SimpleNamespace(getpwnam=lambda _:SimpleNamespace(pw_uid=905))}),patch.object(Path,'read_text') as read,patch('http.client.HTTPConnection') as conn:
            for one in (record.replace('0100007F','00000000'),record.replace('905','906'),record.replace('0A','01')):
                read.return_value='head\n'+one
                self.assertEqual(c.local('site',0),'no')
            read.return_value='head\n'+record*2
            self.assertEqual(c.local('site',0),'unknown')
            conn.assert_not_called()
            read.return_value='head\n'+record
            req=conn.return_value
            for code,result in [(200,'ok'),(503,'no'),(302,'unknown'),(401,'unknown')]:
                req.getresponse.return_value.status=code
                self.assertEqual(c.local('site',0),result)
                conn.assert_called_with('127.0.0.1',20241,timeout=.55)
                req.request.assert_called_with('GET','/ready')
    def test_worker_malformed(self):
        for reply in [[],['ok'],['ok','grant'],['ok','ok','ok']]:
            with patch.object(c.subprocess,'run',return_value=SimpleNamespace(stdout=json.dumps(reply))):
                with self.assertRaises(ValueError):c.run_check(0)
    def test_no_access_when_locked(self):
        wifi=Mock()
        live=s.Live(wifi)
        with patch.object(s,'permitted',return_value=False):
            self.assertIsNone(live.snapshot())
            wifi.current.assert_not_called()
    def test_late_answer(self):
        wifi=Mock()
        live=s.Live(wifi)
        seq=iter([('a',)*4,('b',)*4])
        def advance():
            v=next(seq)
            if v[0]=='b':live.closed.set()
            return (0,*v)
        with patch.object(live,'snapshot',side_effect=advance),patch.object(s,'valid_host',return_value=True),patch.object(s,'run_check',return_value=('ok','ok')):
            live.worker()
        self.assertIsNone(live.result)
    def test_invalidate(self):
        live=s.Live(None)
        live.result=(0,b'one',time.monotonic(),('ok','no'))
        self.assertEqual(live.values(b'one'),('ok','no'))
        self.assertEqual(live.values(b'two'),c.EMPTY)
        live.invalidate()
        self.assertEqual(live.values(b'one'),c.EMPTY)
        live.result=(1,b'one',time.monotonic()-16,('ok','ok'))
        self.assertEqual(live.values(b'one'),c.EMPTY)
    def test_draw(self):
        n=w.Network(b'Test',3,'WPA2',True)
        a,ba=wp.details(u,n,channels=c.EMPTY)
        plain,bp=wp.listing(u,[n])
        for x in c.STATES:
            for y in c.STATES:
                b,bb=wp.details(u,n,channels=(x,y))
                preview,buttons=wp.listing(u,[n],channels=(x,y))
                self.assertEqual(ba,bb)
                self.assertEqual(bp,buttons)
                self.assertEqual([k for k,_ in bb],['back','auto','forget'])
                self.assertEqual(a.size,(320,172))
                self.assertEqual(a.crop((0,84,320,172)).tobytes(),b.crop((0,84,320,172)).tobytes())
                if (x,y)!=c.EMPTY:
                    self.assertIsNotNone(ImageChops.difference(a,b).getbbox())
                    self.assertIsNotNone(ImageChops.difference(plain,preview).getbbox())
    def test_repaint_during_touch(self):
        t=[0.]
        nav=Controls()
        mock=Mock()
        def step(*args):
            t[0]+=.12
            if t[0]>.4:raise AssertionError('gesture lost')
            return [('down' if t[0]<.2 else 'up',30,20,t[0])],[]
        nav.read=step
        with patch.object(time,'monotonic',lambda:t[0]):
            res=touch_ui.choose_row(nav,mock,Mock(),u,'test',[],repaint=lambda:t[0])
        self.assertEqual(res,'back')
        self.assertEqual(mock.show.call_count,1)
if __name__=='__main__':unittest.main()
