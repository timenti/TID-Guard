"""Synthetic WLAN and touch tests. Never open devices or a real control socket."""
import os,sys,types,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from PIL import ImageFont
from functools import lru_cache
ROOT=Path(__file__).resolve().parent
sys.path[:0]=[str(ROOT),str(ROOT/'apps/Guard')]
if os.name=='nt':sys.modules.setdefault('fcntl',types.SimpleNamespace())
import wifi_link as w, wifi_panel as wp, preferences as pref,tid_ui,keyboard_ui, touch_ui
from panel import Gesture
@lru_cache(maxsize=24)
def face(size,bold=False):
    return ImageFont.truetype(str(Path(os.environ.get('LCD_FONTS','/usr/share/fonts/truetype/dejavu'))/('DejaVuSans'+('-Bold' if bold else '')+'.ttf')),size)
u=types.SimpleNamespace(face=face)
class Stub(w.Wifi):
    def __init__(self):self.actions=[];self.active=b'2';self.fail=False;self.lease=True
    def ask(self,command):
        self.actions.append(command)
        if command==b'LIST_NETWORKS':return b'2\told\tany\t[CURRENT]\n8\tguest\tany\t[DISABLED]'
        if command==b'ADD_NETWORK':return b'4'
        if command.startswith(b'GET_NETWORK'):return b'WPA-PSK'
        if command.startswith(b'SELECT_NETWORK '):self.active=command.split()[1]
        if command==b'SAVE_CONFIG' and self.fail:raise w.Unavailable()
        return b'OK'
    def state(self):
        return {b'id':self.active,b'wpa_state':b'COMPLETED',b'ssid':{b'2':b'old',b'4':b'new',b'8':b'guest'}[self.active]}
    def wait(self,i,seconds=13,ip=False):return i==b'2' or self.lease
class Radio(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home=Path(tmp.name)
        p=patch.multiple(w,permitted=lambda:True,MARK=home/'mark',AUTO=home/'vendor',lease=lambda *a:None)
        p.start();self.addCleanup(p.stop)
        self.w=Stub()
        self.n=w.Network(b'new',3,'WPA2')
        self.w.pin(b'old')
    def test_inventory(self):
        rows=b'x\t2412\t-72\t[WPA2-PSK-CCMP][ESS]\tLab\\x20AP\nx\t2462\t-52\t[WPA2-PSK-CCMP][ESS]\tLab AP\nx\t5180\t-55\t[ESS]\t\\x0a'
        nets=w.inventory(rows,b'old')
        self.assertEqual([(n.name,n.level) for n in nets],[('old',2),('Lab AP',3)])
        self.assertEqual(w.inventory(rows+b'\nx\t5180\t-55\t[ESS]\tLab AP')[0].security,'Другая')
    def test_wpa(self):
        self.w.join(self.n,'sample-value')
        self.assertTrue(self.w.auto(b'new'))
        self.assertIn(b'SAVE_CONFIG',self.w.actions)
        self.assertNotIn(b'sample-value',b' '.join(self.w.actions)+w.AUTO.read_bytes())
    def test_dhcp_revert(self):
        self.w.lease=False
        with self.assertRaises(w.Unavailable):self.w.join(self.n,'sample-value')
        self.assertEqual(self.w.active,b'2')
        self.assertIn(b'REMOVE_NETWORK 4',self.w.actions)
        self.assertNotIn(b'SAVE_CONFIG',self.w.actions)
        self.assertTrue(self.w.auto(b'old'))
    def test_save_revert(self):
        self.w.fail=True
        with self.assertRaises(w.Unavailable):self.w.join(self.n,'sample-value')
        self.assertTrue(self.w.auto(b'old'))
        self.assertEqual(self.w.active,b'2')
    def test_saved(self):
        self.w.join(w.Network(b'guest',2,'WPA2'),None)
        self.assertNotIn(b'ADD_NETWORK',self.w.actions)
        self.assertTrue(self.w.auto(b'guest'))
    def test_off(self):
        self.w.power(False)
        self.assertEqual(self.w.home(),('Выключен',-1))
        self.assertEqual(self.w.scan(),[])
        self.w.power(True)
        self.assertFalse(w.MARK.exists())
    def test_reject(self):
        with patch.object(w,'permitted',lambda:False):
            with self.assertRaises(w.Unavailable):self.w.join(self.n,'sample-value')
            with self.assertRaises(w.Unavailable):self.w.power(False)
            with self.assertRaises(w.Unavailable):w.Wifi().ask(b'STATUS')
        self.assertFalse(self.w.actions)
        with self.assertRaises(w.Unavailable):self.w.join(w.Network(b'guest',2,'Открытая'),None)
        with self.assertRaises(ValueError):self.w.join(self.n,'short')
        with self.assertRaises(w.Unavailable):self.w.pin(b'$(x)')
        with self.assertRaises(w.Unavailable):self.w.join(w.Network(b'a\nb',1,'WPA2'),'sample-value')
        self.assertNotIn(b'ADD_NETWORK',self.w.actions)
    def test_forget(self):
        with self.assertRaises(w.Unavailable):self.w.forget(b'guest')
        self.w.forget(b'old')
        self.assertIn(b'REMOVE_NETWORK 2',self.w.actions)
        self.assertFalse(self.w.auto(b'old'))
class Touch(unittest.TestCase):
    def test_swipe(self):
        def swipe(points,y=107):
            g=Gesture(.5)
            for i,x in enumerate(points):
                kind='down' if not i else 'up' if i==len(points)-1 else 'move'
                at=1+i*.09
                result=touch_ui.swipe(g,(kind,x,y,at),at)
            return result
        self.assertEqual(swipe([54,133,250,276]),'slide')
        for p in ([54,270],[54,260,271],[127,154,260,280],[54,120,240,94],[54,130,220,246]):
            self.assertNotEqual(swipe(p),'slide')
        self.assertNotEqual(swipe([54,130,260,285],33),'slide')
    def test_panel(self):
        data=[w.Network(b'X'*32,3,'WPA2',True),w.Network(b'b',2,'WPA3'),w.Network(b'c',1,'Открытая')]
        for pos in range(3):
            im,buttons=wp.listing(u,data,pos)
            self.assertEqual(im.size,(320,172))
            self.assertEqual(len(buttons),2+2*min(2,3-pos))
            for _,(x,y,x2,y2) in buttons:self.assertTrue(0<=x<x2<320 and 0<=y<y2<172)
        for im in [wp.details(u,data[0],'192.0.2.1',True)[0],wp.wait_screen(u,'Test','Test',2),pref.surface(u,'Экран',100,3),tid_ui.launcher(face,4,(4,2,7),('W'*32,2))]:
            self.assertEqual(im.size,(320,172))
    def test_wheel(self):
        from PIL import ImageChops
        render=lambda n:tid_ui.launcher(face,n,(1,3,2),('Lab',2))
        plain=render(-1)
        for i,(l,t,r,b) in enumerate(tid_ui.RECT):
            delta=ImageChops.difference(render(i),plain)
            x,y,u,v=delta.getbbox()
            self.assertTrue(l<=x<u<=r+1 and t<=y<v<=b+1)
            if i<4:
                self.assertIsNone(delta.crop((132,60,188,112)).getbbox())
                # The rounded cutouts share bounding boxes but no rim pixels.
                to_mask=lambda x:x.convert("L").point(lambda px:255 if px else 0)
                for j in range(i+1,5):
                    other=ImageChops.difference(render(j),plain)
                    self.assertIsNone(ImageChops.multiply(to_mask(delta),to_mask(other)).getbbox())
        self.assertGreater(min(plain.getpixel((70,2))),45)
    def test_security_menu(self):
        for action in ('guests','storage','sessions'):
            with patch.object(pref,'choose_row',side_effect=['security',action]) as pick,patch.object(pref,'level',return_value=28):
                self.assertEqual(pref.settings(None,None,None,u,pref.DEFAULT),action)
                self.assertIn(action,[k for k,*_ in pick.call_args.args[5]])
        with patch.object(pref,'choose_row',side_effect=['security','back','back']),patch.object(pref,'level',return_value=28):
            self.assertIsNone(pref.settings(None,None,None,u,pref.DEFAULT))
    def test_mask(self):
        def draw(s):return keyboard_ui.Editor('Длинная подпись '*4,True,s).frame(face)[0].tobytes()
        self.assertEqual(draw('ab123'),draw('ba321'))
        self.assertNotEqual(draw(''),draw('12345'))
    def test_limits(self):
        with tempfile.TemporaryDirectory() as d,patch.object(pref,'PATH',Path(d)/'settings'):
            obj=pref.load()
            pref.save(obj,'delay',3)
            self.assertEqual(pref.load()['delay'],3)
            pref.save(obj,'delay',86400)
            self.assertEqual(pref.load()['delay'],5)
if __name__=='__main__':unittest.main()
