"""Cross-screen navigation, motion and dormant installation contracts."""
from test_r25 import ut,temp,C,u,lcd,Mock,patch,NS,Path,vg,b,t
from PIL import Image,ImageChops
from unittest.mock import AsyncMock
import sys
# test_r24 supplies the offline face. Resolve UI modules from the staged
# candidate even if this suite runs on its own, before test_home_exit.
sys.path[:0]=[str(C/'panel'),str(C/'panel/apps/Guard')]
import lcd_engine as engine,lcd_style as style,activity,vpn_menu,net_scope,asyncio
import wifi_status,wifi_link
import ast,json

class Motion(ut.TestCase):
    def test_press_keeps_group_edges_and_scrollbar(self):
        import preferences
        rows=preferences.settings_rows(preferences.DEFAULT,'Test','Выкл.',64)
        im,buttons=t.rows(u,'Настройки',rows,0,None,focus=None,compact=True)
        for key,box in buttons[1:]:
            press=engine.PressMotion()
            press.push((key,box,0),0)
            for now in (.02,.04,.06,.10,.12):
                press.tick(now)
                result=press.paint(im.copy())
                self.assertIsNotNone(ImageChops.difference(im,result).getbbox())
                for x,r in ((0,4),(im.info['thumb'][0],320)):
                    area=(x,0,r,172)
                    self.assertEqual(im.crop(area).tobytes(),result.crop(area).tobytes())

    def test_press_has_one_stroke_without_ghosts(self):
        image=engine.canvas()
        image.paste('white',(14,63,15,80))
        press=engine.PressMotion()
        press.push(('row',(3,42,315,84),0),0)
        for i in range(1,10):
            press.depth=i/10
            result=press.paint(image.copy())
            pixels=[x for x in range(40) if result.getpixel((x,71))[0]>28]
            self.assertTrue(pixels)
            self.assertLessEqual(max(pixels)-min(pixels),1)
            self.assertEqual(result.crop((0,0,320,42)).getbbox(),None)
            self.assertEqual(result.getpixel((100,64)),(0,0,0))

    def test_motion_modules_are_staged(self):
        import controls,touch_ui,editor,panel
        for module in (engine,style,activity,controls,touch_ui,editor,panel,vpn_menu):
            self.assertIn(C,Path(module.__file__).parents,module.__file__)

    def test_expired_request_never_marks_or_activates_hidden_target(self):
        from controls import Controls
        from touch_ui import BACK,SECONDARY,PRIMARY,request_frame
        buttons=[('exit',BACK),('deny',SECONDARY),('next',PRIMARY)]
        for i in (1,2):
            nav=Controls()
            nav.reset('request',0,i,True)
            for remaining in (1,0):
                image=request_frame(u,'Подключение','Телефон','123456',remaining,'Далее','phone')
                self.assertEqual(nav.decorate(image,buttons,u).tobytes()==image.tobytes(),remaining==0)
            nav.read=Mock(return_value=([],['click']))
            self.assertIsNone(nav.action(Mock(),None,NS(press=None),buttons,u,'request',image,idle=False))
            nav.read=Mock(return_value=([('up',233,153,0)],[]))
            self.assertIsNone(nav.action(Mock(),None,NS(press=None),buttons,u,'request',None,idle=False))

    def test_permissions_use_rendered_row_positions(self):
        from editor import Editor
        ed=Editor(dict(enabled=False,auto=False,tools=[],name='Test'))
        self.assertFalse(ed.limit)
        for y,key in [(78,'restore'),(138,'erase'),(107,None),(109,None)]:
            ed.touch(('down',120,y,1),0,1)
            self.assertEqual(ed.touch(('up',120,y,1.04),0,1.04),key)
        ed=Editor.visit()
        top=ed.paint(u,1)
        ed.offset=ed.limit
        bottom=ed.paint(u,1)
        self.assertEqual(top.info['thumb'][1],48)
        self.assertEqual(sum(bottom.info['thumb'][1:3]),168)
        self.assertEqual(top.crop((0,0,320,46)).tobytes(),bottom.crop((0,0,320,46)).tobytes())

    def test_guest_panel_presets_preserve_explicit_storage(self):
        import editor
        import itertools
        self.assertEqual((len(editor.PANEL),len(editor.FILES)),(11,7))
        checked=0
        for switches in itertools.product((False,True),repeat=len(editor.FILES)):
            files={name for name,on in zip(sorted(editor.FILES),switches) if on}
            if files and 'storage' not in files:continue
            if 'storage_links' in files and 'storage_download' not in files:continue
            for mode in ('standard','all','none'):
                ed=editor.Editor.visit()
                ed.draft.update(files)
                ed.choose(mode)
                self.assertEqual(ed.draft & editor.FILES,files)
                self.assertEqual(ed.draft & editor.PANEL,editor.PRESETS[mode])
                parts=ed.preview_pages()
                for title in {name for name,_ in parts}:
                    sizes=[len(row) for name,row in parts if name==title]
                    self.assertLessEqual(max(sizes),6)
                    self.assertLessEqual(max(sizes)-min(sizes),1)
                checked+=1
        self.assertEqual(checked,147)
        ed=editor.Editor.visit()
        ed.choose('storage')
        top=ed.paint(u,1)
        ed.offset=ed.limit
        self.assertEqual(top.crop((0,0,320,46)).tobytes(),ed.paint(u,1).crop((0,0,320,46)).tobytes())

    def test_edit_button_focus_readable_inside_bright_surface(self):
        from touch_ui import SAVE
        def action(selected):
            image,d=engine.surface()
            engine.action_button(u,d,SAVE,'Далее',primary=True,focus=selected)
            return image
        diff=ImageChops.difference(action(True),action(False))
        x,y,r,b=diff.getbbox()
        self.assertTrue(SAVE[0]<x<r<=SAVE[2] and SAVE[1]<y<b<=SAVE[3])
        self.assertGreater(diff.convert('L').getextrema()[1],135)

    def test_device_name_and_actor(self):
        from touch_ui import short
        for serial in ('042','043'):
            name='Ноутбук лаборатории · Рабочая станция '+serial
            self.assertTrue(short(u,name,204,13,True,tail=True).endswith(serial))
        self.assertEqual(activity.display_name(u.face,'Александра Волкова',148),'Александра В.')
        self.assertEqual(activity.display_name(u.face,'MCP',148),'MCP')

    def test_history_corners_and_chevron_symmetry(self):
        arrow=engine._parent_chevron()
        self.assertEqual(arrow.tobytes(),arrow.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes())
        for w,h in ((37,37),(110,39),(158,47),(258,50),(258,98),(258,146),(243,137)):
            for mask in engine._sheet_masks(w,h):
                for flip in (Image.Transpose.FLIP_LEFT_RIGHT,Image.Transpose.FLIP_TOP_BOTTOM):
                    self.assertEqual(mask.transpose(flip).tobytes(),mask.tobytes())
                self.assertEqual(mask.getpixel((0,0)),0)
                self.assertEqual(mask.getpixel((w//2,h//2)),255)

    def test_pinned_header_through_back_history(self):
        import preferences as pref
        nav=NS()
        def menu(title):
            page=engine.PassivePage(nav,title,title,True)
            image=t.rows(u,title,pref.delay_rows(5),0,None,'',None,True)[0]
            return page,image
        first,a=menu('Настройки')
        first.paint(a,0,u.face)
        child,b=menu('Экран')
        disc=(4,2,41,39)
        wanted=a.crop(disc).tobytes()
        def check(image):
            self.assertEqual(image.crop(disc).tobytes(),wanted)
            # A second Back icon cannot travel across the empty title strip.
            self.assertEqual(image.crop((47,1,318,7)).getbbox(),None)
        for i in range(19):
            check(child.paint(b,1+i/60,u.face))
        child.back.event(('down',23,20,2.),2.,0)
        child.due(2.6)
        child.due(2.9)
        overlay=child.paint(b,2.9,u.face)
        # A long hold replaces the disc, unlike normal push/pop navigation.
        center=(10,8,35,33)
        self.assertNotEqual(overlay.crop(center).tobytes(),a.crop(center).tobytes())
        self.assertEqual(child.back.row(22,20),0)
        self.assertTrue(child.flow.jump('Настройки'))
        parent,_=menu('Настройки')
        for i in range(18):
            image=parent.paint(a,3+i/60,u.face)
            if not i:self.assertEqual(image.tobytes(),overlay.tobytes())
            if i>=9:check(image)
        self.assertIsNone(parent.flow.sheet)
        self.assertEqual(image.tobytes(),a.tobytes())

    def test_back_menu_replaces_button_and_cancels(self):
        import preferences as pref
        image=t.rows(u,'Экран',pref.delay_rows(5),0,None,'',None,True)[0]
        for rows in (1,2,3):
            flow=engine.Navigation()
            for i in range(rows+1):flow.go(i,'Экран '+str(i))
            menu=engine.BackMenu(flow)
            menu.event(('down',22,20,0.),0.,0.)
            menu.tick(.52)
            self.assertEqual(menu.paint(image,u.face).tobytes(),image.tobytes())
            menu.tick(.80)
            self.assertEqual(menu.event(('up',22,20,.81),.81,0.),(True,None))
            opened=menu.paint(image,u.face)
            self.assertEqual((menu.left,menu.top),style.BACK_RIM[:2])
            # Only one white arrow is present on the whole first line.
            ink=opened.crop((0,0,45,48)).convert('L').point(lambda p:255 if p>145 else 0)
            self.assertEqual(ink.getbbox(),(23,19,31,34))
            self.assertEqual(menu.row(22,20),0)
            self.assertEqual(menu.row(22,20+48*(rows-1)),rows-1)
            self.assertIsNone(menu.row(22,20+48*rows))
            for kind in ('down','up'):
                self.assertEqual(menu.event((kind,300,120,.9),.9,0.),(True,None))
            menu.tick(1.)
            midway=menu.paint(image,u.face)
            self.assertNotEqual(midway.tobytes(),opened.tobytes())
            self.assertNotEqual(midway.tobytes(),image.tobytes())
            menu.tick(1.2)
            self.assertFalse(menu.visible)
            self.assertIsNone(flow.target)
            self.assertEqual(menu.paint(image,u.face).tobytes(),image.tobytes())

    def test_slide_endpoints_and_parallax(self):
        old=Image.new('RGB',style.SIZE,'#501060')
        new=Image.new('RGB',style.SIZE,'#1c2050')
        for back in (False,True):
            self.assertIs(engine.slide(old,new,0,back),old)
            self.assertIs(engine.slide(old,new,1,back),new)
            a=engine.slide(old,new,.25,back)
            self.assertIsNotNone(ImageChops.difference(old,a).getbbox())
            self.assertIsNotNone(ImageChops.difference(new,a).getbbox())
            self.assertEqual(a.getpixel((310,80)),(old if back else new).getpixel((310,80)))

    def test_same_level_and_poll_do_not_push(self):
        nav=NS()
        for i in range(10):
            page=engine.PassivePage(nav,('list',3),'Устройства',True)
            page.paint(engine.canvas(),1+i,u.face)
            self.assertIsNone(page.flow.next)
        self.assertEqual(len(nav.navigation.stack),1)
        other=engine.PassivePage(nav,('list',5),'Устройства',True)
        self.assertEqual(len(other.back.parents),1)
        self.assertEqual(other.flow.effect,('push',))
        parent=engine.PassivePage(nav,('list',3),'Устройства',True)
        self.assertEqual(parent.flow.effect,('back',))
        self.assertEqual(len(parent.flow.stack),1)

    def test_history_in_real_settings_loop(self):
        from controls import Controls
        import preferences as pref
        import time
        nav=Controls()
        nav.last=0.
        state=dict(pref.DEFAULT,transition=True)
        root=engine.navigation(nav)
        root.go(engine._HOME,'Главное меню')
        root.paint(engine.canvas(),0.)
        # Enter Screen > Clock, hold Back, release, choose Settings, then leave.
        for_target=[(.45,'down',135,150),(.56,'up',135,150),
                    (1.,'down',120,145),(1.11,'up',120,145),
                    (1.61,'down',23,20),(2.43,'up',23,20),
                    (2.65,'down',91,80),(2.75,'up',91,80),
                    (3.15,'down',23,20),(3.25,'up',23,20)]
        steps=iter(for_target)
        next_event=next(steps)
        now=0.
        popups=[]
        painted=[]
        def draw(im):
            self.assertEqual(im.size,style.SIZE)
            painted.append(root.stack[-1][1])
            if 2.34<now<2.74:popups.append(im.tobytes())
        def read(touch,wait):
            nonlocal now,next_event
            self.assertLess(len(painted),400)
            if next_event is None:raise AssertionError('unexpected extra input')
            stamp,kind,x,y=next_event
            if now+wait+.000001<stamp:
                now+=max(.000001,wait)
                return [],[]
            now=stamp
            nav.last=now
            next_event=next(steps,None)
            return [(kind,x,y,stamp)],[]
        nav.read=read
        with patch.object(time,'monotonic',lambda:now),patch.object(pref,'load',return_value=state), \
             patch.object(pref,'level',return_value=70) as level,patch.object(wifi_link,'Wifi') as wifi, \
             patch.object(lcd,'menu_name',return_value='Выкл.'),patch.object(pref,'save') as save:
            wifi.return_value.home.return_value=('Home',None)
            result=pref.settings(nav,NS(show=draw),Mock(),u,state)
        self.assertIsNone(result)
        self.assertIsNone(next_event)
        self.assertTrue(popups)
        self.assertIn('Возврат к часам',painted)
        self.assertNotIn('Экран',painted[painted.index('Возврат к часам'):])
        self.assertEqual(painted[-1],'Настройки')
        self.assertIsNone(root.target)
        save.assert_not_called()
        for args in level.call_args_list:self.assertFalse(args.args)

    def test_history_disabled_effects_does_not_restore_commands(self):
        flow=engine.Navigation()
        for n in range(6):flow.go(n,'Страница '+str(n),False)
        b=engine.BackMenu(flow)
        self.assertFalse(b.event(('down',23,21,0.),0.,0.)[0])
        b.tick(.55)
        self.assertTrue(b.visible)
        self.assertEqual(b.event(('up',23,20,.62),.62,0.),(True,None))
        self.assertIsNone(flow.target)
        self.assertFalse(flow.jump(('secret',)))
        for _ in range(5):b.turn(1,.7)
        self.assertEqual(b.offset,2)
        self.assertEqual(b.turn('click',.80),'back')
        for n in (4,3,2,1):self.assertFalse(flow.go(n,str(n),False))
        self.assertTrue(flow.go(0,'Root',False))
        self.assertEqual(len(flow.stack),1)
        self.assertIsNone(flow.effect)

    def test_history_never_opens_on_slide_or_short_press(self):
        nav=NS()
        engine.PassivePage(nav,'a','A',True)
        page=engine.PassivePage(nav,'b','B',True)
        back=page.back
        for kind,x in [('up',23),('move',89),('cancel',23)]:
            back.event(('down',23,17,1.),1.,1.)
            back.event((kind,x,17,1.3),1.3,1.)
            back.tick(1.7)
            self.assertFalse(back.visible)
        self.assertIsNone(page.flow.target)

    def test_protected_screen_never_cached(self):
        reveal=engine.Reveal(0.,.16,True)
        original=Image.new('RGB',style.SIZE,'#283446')
        self.assertIsNotNone(ImageChops.difference(reveal.paint(original,.03),original).getbbox())
        self.assertIs(reveal.paint(original,.16),original)
        self.assertFalse(any(isinstance(v,Image.Image) for v in vars(reveal).values()))
        self.assertIsNone(reveal.next)

    def test_glass_and_refresh(self):
        nav=NS()
        for enabled in (False,True):
            nav.navigation=engine.Navigation()
            page=engine.PassivePage(nav,1,'Сеть',enabled)
            base=engine.canvas()
            t.toggle(base,277,100,False)
            page.paint(base,0.,u.face)
            final=engine.canvas()
            t.toggle(final,277,100,True)
            page=engine.PassivePage(nav,1,'Сеть',enabled)
            page.paint(final,.4,u.face)
            mid=page.paint(final,.51,u.face)
            self.assertEqual(mid.tobytes()!=final.tobytes(),enabled)
            self.assertEqual(mid.crop((0,0,235,172)).tobytes(),final.crop((0,0,235,172)).tobytes())
            self.assertEqual(page.paint(final,.63,u.face).tobytes(),final.tobytes())
            self.assertIsNone(page.flow.next)
            self.assertEqual(page.delay(4.),.25)

    def test_opaque_toolbar_and_taps_unchanged_at_every_offset(self):
        import preferences as pref
        items=pref.settings_rows(pref.DEFAULT,'Home','Выкл.',68)
        menu=engine.Menu('Настройки',len(items),True,None,{'Настройки':1})
        expected,taps=t.rows(u,'Настройки',items,1,None,'',None,True)
        im=menu.draw(t.rows,u,items,'',True)
        self.assertEqual(menu.taps,taps)
        self.assertEqual(im.crop((0,41,320,172)).tobytes(),expected.crop((0,41,320,172)).tobytes())
        self.assertEqual(im.tobytes(),expected.tobytes())
        self.assertEqual(im.getpixel((61,31)),(0,0,0))
        for offset in range(4):
            page=engine.Menu('Настройки',len(items),True,None,{'Настройки':offset})
            actual=page.draw(t.rows,u,items,'',True)
            self.assertEqual(actual.crop((0,0,320,41)).tobytes(),expected.crop((0,0,320,41)).tobytes())
        self.assertEqual(style.MAX_FPS,60)

    def test_dial_focus_is_a_single_stationary_layer_on_both_edges(self):
        import preferences as pref
        data=pref.settings_rows(pref.DEFAULT,'Home','Выкл.',64)
        def page(pos,index):
            menu=engine.Menu('Настройки',len(data),True,None,{'Настройки':pos})
            menu.focus=index
            return menu.draw(t.rows,u,data,'',True)
        for start,end,idx in ((0,1,3),(1,0,1)):
            a,b=page(start,idx),page(end,idx)
            plain_a,plain_b=page(start,None),page(end,None)
            _,(x,y,r,v)=b.info['dial_overlay']
            for n in range(25):
                args=(n/24,43*(end-start),start,end)
                frame=engine._scroll(a,b,*args)
                plain=engine._scroll(plain_a,plain_b,*args)
                self.assertEqual(ImageChops.difference(frame,plain).getbbox(),(x,y,r+1,v+1))

    def test_scrolling_keeps_one_continuous_thumb_and_fixed_outer_corners(self):
        import preferences as pref
        data=pref.settings_rows(pref.DEFAULT,'Home','Выкл.',64)
        for compact,step in ((True,43),(False,64)):
            def screen(pos,compact=compact):
                return engine.Menu('Настройки',len(data),compact,None,{'Настройки':pos}).draw(
                    t.rows,u,data,'',compact)
            a,b=screen(1),screen(2)
            self.check_rail(a,b,step,1,2,True)
            self.check_rail(b,a,-step,2,1,True)
            # At half a row the previous and next labels still cross the
            # viewport. A container with only its dividers is a regression.
            if compact:
                mid=engine._scroll(a,b,1-.5**(1/3),43,1,2)
                self.assertGreater(mid.crop((50,41,200,58)).getextrema()[0][1],120)
                self.assertGreater(mid.crop((50,153,200,170)).getextrema()[0][1],120)
                track=Image.new('RGB',(222,172))
                track.paste(a.crop((51,41,273,84)))
                track.paste(b.crop((51,41,273,170)),(0,43))
                for n in range(1,24):
                    im=engine._scroll(a,b,n/24,43,1,2)
                    offset=round(43*engine._curve(n/24))
                    # Check all glyphs between the two 6 px lips, not just
                    # whether a few bright pixels occur somewhere in the list.
                    expected=track.crop((0,6+offset,222,123+offset))
                    diff=ImageChops.difference(im.crop((51,47,273,164)),expected)
                    self.assertLessEqual(max(diff.getextrema()[0]),30)

    def check_rail(self,a,b,step,first,last,single=False):
        x,y,h=a.info['thumb'][:3]
        prev=y
        for n in range(25):
            im=engine._scroll(a,b,n/24,step,first,last)
            self.assertEqual(im.crop((0,0,320,41)).tobytes(),b.crop((0,0,320,41)).tobytes())
            ys=[k for k in range(41,172) if im.getpixel((x+1,k))[0]>90]
            self.assertEqual(len(ys),h)
            self.assertEqual(ys,list(range(ys[0],ys[0]+h)))
            self.assertGreaterEqual((ys[0]-prev)*step,0)
            prev=ys[0]
            if single:
                self.assertTrue(all(im.getpixel((4,k))[0]>=23 for k in range(58,152)))
                self.assertEqual(im.getpixel((2,41)),(0,0,0))
                self.assertEqual(im.getpixel((317,168)),(0,0,0))
        self.assertEqual(prev,b.info['thumb'][1])

    def test_scrolling_across_wifi_headings_and_split_groups(self):
        import wifi_panel
        nets=[NS(raw=bytes([i]),name='Network '+str(i),security='WPA',level=2,active=False)
              for i in range(6)]
        scans=[wifi_panel.listing(u,nets,pos,known={n.raw for n in nets[:2]})[0] for pos in range(4)]
        for n in range(1,24):
            im=engine._scroll(scans[1],scans[2],n/24,64,1,2)
            self.assertGreater(im.crop((16,41,195,100)).getextrema()[0][1],135)
            self.assertGreater(im.crop((16,75,195,154)).getextrema()[0][1],190)
        # Once the last known network starts leaving, its title travels with
        # it. The next title is never directly below a stale pinned label.
        for n in range(1,66):
            phase=1-(1-n/66)**(1/3)
            for a,b,progress,step in ((1,2,phase,64),(2,1,1-(n/66)**(1/3),-64)):
                im=engine._scroll(scans[a],scans[b],progress,step,a,b)
                if 20<=n<=40:
                    # The old title band now contains the last network row.
                    self.assertGreater(im.getpixel((190,53))[0],15)
                if 20<=n<=59:
                    # The end of «Известные сети» is wider than both the
                    # fixture SSID and «Другие сети». It must leave the band.
                    self.assertLess(im.crop((126,41,154,61)).getextrema()[0][1],95)
                if n<=59:
                    heading=im.crop((16,107-n,155,127-n))
                    self.assertEqual(heading.tobytes(),scans[2].crop((16,41,155,61)).tobytes())
                if n>=50:
                    self.assertGreater(im.crop((16,41,170,82)).getextrema()[0][1],135)
        with patch.object(lcd,'snapshot',return_value=('direct','off','ok',0)):
            pages=[lcd.network_page(u,'Home','192.0.2.1',False,('ok','ok'),pos,
                        settings=(False,set()))[0] for pos in range(5)]
        for group,step in ((scans,64),(pages,43)):
            for pos,(a,b) in enumerate(zip(group,group[1:])):
                self.check_rail(a,b,step,pos,pos+1)
                self.check_rail(b,a,-step,pos+1,pos)

    def test_reject_tap_under_moving_page(self):
        nav=NS()
        flow=engine.navigation(nav)
        flow.go(1,'A')
        flow.paint(engine.canvas(),0.)
        page=engine.PassivePage(nav,2,'B',True)
        page.paint(engine.canvas(),1.,u.face)
        g=NS(press=None)
        for t0,kind in [(1.07,'down'),(1.14,'up')]:
            self.assertTrue(page.event((kind,90,90,t0),t0,1.,g)[0])
        self.assertIsNone(g.press)
        self.assertFalse(page.event(('down',90,90,1.35),1.35,1.,g)[0])

class Engine(ut.TestCase):
    def test_failed_preference_write_preserves_settings(self):
        import preferences as prefs
        path=temp(self)/'prefs.json'
        cfg=dict(prefs.DEFAULT)
        with patch.object(prefs,'PATH',path):
            prefs.save(cfg,'delay',3)
            for op in ('fsync','replace'):
                with patch.object(prefs.os,op,side_effect=OSError('full')):
                    self.assertRaises(OSError,prefs.save,cfg,'delay',5)
                self.assertEqual(cfg['delay'],3)
                self.assertEqual(prefs.load()['delay'],3)
                self.assertEqual(list(path.parent.iterdir()),[path])

    def test_components(self):
        self.assertIs(t.action_button,engine.action_button)
        self.assertIs(activity.Dissolve,engine.Dissolve)
        self.assertEqual(Path(engine.__file__).parent,C/'panel')
        self.assertRaises(ValueError,engine.check_frame,Image.new('RGB',(319,172)))
        self.assertRaises(ValueError,engine.check_frame,Image.new('L',style.SIZE))
        self.assertEqual(engine.frame_delay(0,True),1/60)
        self.assertEqual(engine.frame_delay(.01,False),1/60)
        self.assertGreater(engine.frame_delay(.03,False),.03)
        self.assertTrue(all(0<=engine.eased(x/128)<=1 for x in range(129)))
    def test_reuse(self):
        source=[('a','Тест','sun'),('b','Сеть','wifi3'),('c','Права','shield'),('d','Журнал','log')]
        pos={}
        m=engine.Menu('Тест',4,True,None,pos)
        render=Mock(wraps=t.rows)
        def paint():return m.draw(render,u,source,'',True)
        still=paint().tobytes()
        for i in range(3):
            m.turn(1)
            self.assertNotEqual(paint().tobytes(),still)
            self.assertEqual(m.base.tobytes(),still)
            self.assertEqual(m.select(None),source[i][0])
        render.assert_called_once()
        m.turn(1);paint()
        self.assertEqual(render.call_count,2)
        self.assertEqual(m.select(None),'d')
        self.assertEqual(pos['Тест'],1)
        m.invalidate();paint()
        self.assertEqual(render.call_count,3)
    def test_one_row_two_targets(self):
        for main,(extra,action) in engine.INLINE_ACTIONS.items():
            items=[('back',style.BACK),((main,1),(3,50,242,92)),((extra,1),(245,50,315,92))]
            self.assertEqual(engine.dial_targets(items),[items[0],((action,1),(3,50,315,92))])
            for secondary in [((extra,2),(245,50,315,92)),((extra,1),(245,93,315,136)),('save',(245,50,315,92))]:
                test=items[:2]+[secondary]
                self.assertEqual(engine.dial_targets(test),test)
    def test_shared_runtime(self):
        # Flag new independent window implementations at build time.
        for path in (C/'panel').rglob('*.py'):
            if path.name in ('lcd_ink.py','lcd_engine.py','lcd_style.py'):continue
            tree=ast.parse(path.read_text('utf8'))
            for node in ast.walk(tree):
                if isinstance(node,ast.ImportFrom):
                    self.assertNotEqual(node.module,'lcd_ink',path)
                if isinstance(node,(ast.ClassDef,ast.FunctionDef)):
                    self.assertNotIn(node.name,{'Dissolve','Menu','dial_targets','list_focus','action_button','_focus_mask'},path)
                if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and node.func.attr=='new' and len(node.args)>1:
                    if isinstance(node.args[1],ast.Tuple) and all(isinstance(v,ast.Constant) for v in node.args[1].elts):
                        self.assertNotEqual(tuple(v.value for v in node.args[1].elts),style.SIZE,path)

class Standby(ut.TestCase):
    def setUp(self):
        root=temp(self)
        self.hold=root/'hold'
        self.hold.touch()
        for obj,key,p in [(net_scope,'HOLD',self.hold),(vg,'HOLD',self.hold),(net_scope,'FILE',root/'policy')]:
            mock=patch.object(obj,key,p);mock.start();self.addCleanup(mock.stop)
    def test_no_activation(self):
        self.assertEqual(net_scope.read(),net_scope.OFF)
        self.assertRaises(PermissionError,net_scope.toggle_master,lambda:True)
        self.assertRaises(PermissionError,net_scope.set_network,b'test',True,lambda:True)
        self.assertFalse(net_scope.FILE.exists())
        with patch.object(b.transport,'capability',side_effect=AssertionError):
            with self.assertRaises(b.Stopped):asyncio.run(b.main())
        with patch.object(vpn_menu,'permitted',return_value=True),patch.object(vpn_menu,'channel',side_effect=AssertionError):
            self.assertEqual(vpn_menu.call('list'),{'error':'disabled'})
    def test_read_only(self):
        ch=Mock()
        ch.principal.role='owner'
        ch.visit_end=ch.waiting_guest=None
        ch.files_only=False;ch.operations={}
        ch.gateway.authenticate=AsyncMock(return_value=True)
        ch.local_response=AsyncMock()
        def req(method):
            return asyncio.run(vg.owner_request(ch,1,method,'',False,b'',ValueError,TypeError,json.loads))
        with patch.object(vg,'contact',side_effect=AssertionError):
            req('GET');ch.local_response.assert_awaited_once_with(1,{'standby':True,'mode':'off'})
            self.assertRaises(ValueError,req,'POST')
            ch.principal.role='guest'
            self.assertRaises(ValueError,req,'GET')
            ch.local_response.assert_awaited_once()
    def test_direct_and_stale(self):
        d=lcd.DirectStatus()
        with patch.object(wifi_link,'permitted',return_value=True),patch.object(lcd,'_boundary',0),patch.object(wifi_status,'run_check',return_value=('ok','ok')) as current:
            d._sample(0)
            current.assert_called_once_with(0.)
            self.assertEqual(d.read(),('direct','off','ok'))
            with patch.object(lcd,'_boundary',100),patch('threading.Thread') as thread:
                self.assertEqual(d.read()[2],'wait')
                d.read();thread.assert_called_once()
                current.return_value=('no','ok')
                d._sample(100)
                self.assertEqual(d.read()[2],'fault')

