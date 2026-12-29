"""Replay local routes with no physical input and no live requests."""
import sys,os,time,types,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from PIL import Image,ImageChops
from test_r24 import face,u,pref,tid_ui,w,wp
import main
sys.modules['tid_home']=main
import home_loop,desk,device_panel,panel,controls,touch_ui
from contextlib import ExitStack
from types import SimpleNamespace as NS

class Routes(unittest.TestCase):
    def test_return_routes(self):
        for key in ('guests','storage','sessions'):
            for wheel in (False,True):
                with self.subTest(key=key,wheel=wheel):
                    self.route(key,wheel)
    def route(self,key,wheel):
        d=desk.Desk()
        d.poll=lambda:None
        d.feed=NS(socket=None,listen=lambda:None)
        d.paint=lambda _:Image.new('RGB',(320,172))
        nav=controls.Controls()
        display=Mock()
        now=[10.]
        shown=[]
        pos=[r[0] for r in pref.SECURITY].index(key)
        def click(x,y):return [('down',x,y,now[0]),('up',x,y,now[0])],[]
        def turns(t):return [],[t]
        stack=[(158,86)]+([1,1,1,'click']+[1]*(pos+1)+['click'] if wheel else [(90,145),(100,63+pos*43)])+[(21,20),(21,20)]
        def step(*_):
            now[0]+=.4
            nav.last=now[0]
            if not stack:raise Finished
            t=stack.pop(0)
            return click(*t) if isinstance(t,tuple) else turns(t)
        class Finished(Exception):pass
        def choose(focus,state,sleep):
            return home_loop.run(focus,state,nav,display,Mock(),False)
        nav.read=step
        original=tid_ui.rows
        def track(*args):
            frame,buttons=original(*args)
            shown.append([args[1],None])
            return frame,buttons
        with ExitStack() as st:
            st.enter_context(patch.object(time,'monotonic',lambda:now[0]))
            st.enter_context(patch.object(panel,'Screen',return_value=u))
            st.enter_context(patch.object(pref,'account_count',return_value=1))
            st.enter_context(patch.object(pref,'level',return_value=40))
            st.enter_context(patch.object(pref,'load',return_value=dict(pref.DEFAULT)))
            st.enter_context(patch.object(w.Wifi,'home',return_value=('demo',2)))
            st.enter_context(patch.object(tid_ui,'rows',side_effect=track))
            orig_focus=tid_ui.list_focus
            def record(im,buttons,index,tool):
                if index is not None:shown[-1][1]=buttons[index][0]
                orig_focus(im,buttons,index,tool)
            st.enter_context(patch.object(tid_ui,'list_focus',side_effect=record))
            child_menu=st.enter_context(patch.object(home_loop,'local_menu'))
            storage=st.enter_context(patch.object(device_panel,'manage'))
            child=st.enter_context(patch.object(main.subprocess,'Popen'))
            child.return_value.wait.return_value=0
            child.return_value.poll.return_value=0
            with self.assertRaises(Finished):main.desktop(d,choose)
        self.assertEqual(list(map(tuple,shown[-2:])), [('Безопасность',key if wheel else None),('Настройки','security' if wheel else None)])
        self.assertEqual(child.call_count,0)
        self.assertEqual(child_menu.call_count,int(key!='storage'))
        self.assertEqual(storage.call_count,int(key=='storage'))
        if key=='storage':self.assertTrue(storage.call_args.kwargs['settings_only'])
        else:self.assertEqual(child_menu.call_args.args[0],key)
    def test_local_guard_lock(self):
        lock,peer,guests,sessions=Mock(return_value=21),Mock(),Mock(),Mock()
        ui=Mock()
        nav=Mock()
        for key in ('sessions','guests'):
            with patch.object(home_loop,'_menus',return_value=(lock,peer,guests,sessions)),patch.object(os,'close') as close:
                home_loop.local_menu(key,nav,None,Mock(),ui)
                close.assert_called_once_with(21)
        guests.assert_called_once()
        sessions.assert_called_once()
        self.assertFalse(sessions.call_args.kwargs['guard'])
        peer.return_value.close.assert_called_once()
        lock.side_effect=OSError
        with patch.object(home_loop,'_menus',return_value=(lock,peer,guests,sessions)):
            home_loop.local_menu('sessions',nav,None,Mock(),ui)
            sessions.assert_called_once()
            ui.feedback.assert_called_once()
        lock.side_effect=None
        guests.side_effect=touch_ui.ReturnHome()
        with patch.object(home_loop,'_menus',return_value=(lock,peer,guests,sessions)),patch.object(os,'close') as close:
            with self.assertRaises(touch_ui.ReturnHome):
                home_loop.local_menu('guests',nav,None,Mock(),ui)
            close.assert_called_once_with(21)
            self.assertEqual(peer.return_value.close.call_count,2)
    def test_fast_turns_and_tap(self):
        for use_wifi in (False,True):
            stamp=[100.]
            nav=controls.Controls()
            screen=Mock()
            rows=pref.SECURITY
            frames=[]
            def read(*_,stamp=stamp,screen=screen):
                stamp[0]+=.06
                if screen.show.call_count==1:return [],[1,1,'click']
                if screen.show.call_count==2:return [],['click']
                raise AssertionError('unexpected input')
            nav.read=read
            if use_wifi:
                rows=[w.Network(b'lab',3,'WPA2',True)]
            def paint(_ui,title,data,pos,tool,empty,focus,compact,frames=frames,use_wifi=use_wifi):
                frames.append(pos)
                return wp.listing(u,data,pos,focus) if use_wifi else tid_ui.rows(u,title,data,pos,compact=True)
            position={}
            with patch.object(time,'monotonic',lambda stamp=stamp:stamp[0]):
                result=touch_ui.choose_row(nav,screen,Mock(),u,'test',rows,compact=True,
                    position=position,painter=paint,tool=('power','settings') if use_wifi else None)
                self.assertEqual(result,('info',rows[0]) if use_wifi else 'storage')
                self.assertEqual(frames,[0])
                self.assertEqual(position[('wheel','test')],result)
                def tap(*_,stamp=stamp):
                    stamp[0]+=.06
                    return [('down',21,20,stamp[0]),('up',21,20,stamp[0])],[]
                nav.read=tap
                self.assertEqual(touch_ui.choose_row(nav,screen,Mock(),u,'test',rows,compact=True,
                    position=position,painter=paint,tool=('power','settings') if use_wifi else None),'back')
    def test_wifi_worker_completion(self):
        nav=Mock()
        self.assertEqual(wp.progress(nav,Mock(),Mock(),u,'wifi','scan',lambda:3),3)
        for args in nav.read.call_args_list:self.assertEqual(args.args[1],0)
        with self.assertRaises(wp.Unavailable):
            wp.progress(nav,Mock(),Mock(),u,'wifi','scan',Mock(side_effect=OSError))
    def test_journal_parent(self):
        import guard_history
        pos={}
        with patch.object(pref,'level',return_value=24),patch.object(guard_history,'page',return_value=[(7,'','Event')]),patch.object(pref,'choose_row',side_effect=['log',7,'back','back']) as pick:
            self.assertEqual(pref.settings(None,None,None,u,pref.DEFAULT,pos),7)
            self.assertIsNone(pref.settings(None,None,None,u,pref.DEFAULT,pos))
            self.assertEqual([item.args[4] for item in pick.call_args_list],['Настройки','Журнал','Журнал','Настройки'])
    def test_focus_geometry(self):
        def changed(fn,i,box):
            delta=ImageChops.difference(fn(None),fn(i))
            self.assertEqual(delta.getbbox(),box)
            self.assertFalse(any(delta.getpixel((box[0],box[1]))))
        fn=lambda i:tid_ui.rows(u,'Сеансы',pref.SECURITY,tool=('all','exit'),focus=i,compact=True)[0]
        changed(fn,0,(4,2,41,39))
        changed(fn,1,(278,2,315,39))
        wifi=lambda i:wp.listing(u,[w.Network(b'lab',3,'WPA2',True)],focus=i)[0]
        changed(wifi,0,(4,2,41,39))
        changed(wifi,1,(263,8,313,32))
        changed(wifi,3,(283,77,305,99))
        self.assertEqual(tid_ui.BACK,(0,0,50,39))
    def test_legacy_back(self):
        nav=controls.Controls()
        nav.visible=True
        frame=touch_ui.request_frame(u,'Подключение','Test','123456',43,'Проверить','phone')
        result=nav.decorate(frame,[('back',touch_ui.BACK)],u)
        self.assertEqual(ImageChops.difference(frame,result).getbbox(),(10,4,47,41))
        self.assertEqual(frame.crop((0,48,320,172)).tobytes(),result.crop((0,48,320,172)).tobytes())
if __name__=='__main__':unittest.main()
