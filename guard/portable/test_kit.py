"""The contract for a new LCD screen. No devices or network required."""
from test_r25 import t,pref,u,patch,C,Path,ut
from PIL import Image,ImageChops,ImageDraw
import lcd_style as style
from visual_gate import check_gate

class DesignSystem(ut.TestCase):
    def test_actual_panel_components(self):
        for module in (t,style,pref):
            self.assertEqual(Path(module.__file__).parent,C/'panel')
        self.assertEqual(style.SIZE,(320,172))
        self.assertEqual(style.tracks(3),((41,83),(84,126),(127,169)))
        self.assertEqual(style.tracks(2,False),((41,104),(105,168)))
        for args in [(4,),(-1,),(3,False),(3,True,0),(2,True,2)]:
            with self.assertRaises(ValueError):style.tracks(*args)

    def test_all_group_splits(self):
        for compact in [True,False]:
            for n in range(1,1+(3 if compact else 2)):
                for split in [None]+list(range(1,n)):
                    items=style.tracks(n,compact,split)
                    self.assertLess(items[-1][1],style.SIZE[1])
                    for j in range(1,n):
                        self.assertEqual(items[j][0]-items[j-1][1]-1,style.GAP if j==split else 0)

    def test_invalid_page_stopped(self):
        with self.assertRaises(ValueError):t.ListPage(u,'Тест',2,tool=('settings','settings'),power=True)
        page=t.ListPage(u,'Тест',2)
        with self.assertRaises(ValueError):page.item(0,'n','Сеть',switch=True,status='no')
        with self.assertRaises(ValueError):page.item(0,'n','Сеть',status='bad')
        with self.assertRaises(ValueError):page.item(0,'n','Сеть',side='orphan')
        page.item(0,'n','Сеть',status='wait')
        with self.assertRaises(ValueError):page.item(0,'n','Сеть',value='0')
        with self.assertRaises(ValueError):page.finish()

    def test_new_page_defaults(self):
        page=t.ListPage(u,'Параметры',3,power=True,split=2)
        page.item(0,'mode','Автоматически',switch=True)
        page.item(1,'net','Тестовая сеть',value='Готово',redirect=True)
        page.item(2,'link','Соединение',status='wait')
        im,buttons=page.finish()
        self.assertEqual(im.size,style.SIZE)
        self.assertEqual([k for k,_ in buttons],['back','power','mode','net','link'])
        for i,(_,bounds) in enumerate(buttons):
            selected=im.copy()
            t.list_focus(selected,buttons,i)
            changed=ImageChops.difference(im,selected)
            self.assertIsNotNone(changed.crop(bounds).getbbox())

    def test_width_budget(self):
        for size in (26,80,164,215):
            for text in ('Ж'*33,'W'*145,'15:03','​','Офис № 24 / Гости'):
                for tail in (False,True):
                    label,font=style.fit(u.face,text,size,19,True,tail)
                    self.assertLessEqual(font.getlength(label),size)
        self.assertTrue(style.fit(u.face,'W'*90+'1279',96,19,True,True)[0].endswith('1279'))

    def test_long_value_has_its_own_space(self):
        texts=[]
        def record(d,xy,string,*a,**kw):
            if xy[1]>40:texts.append(d.textbbox(xy,string,font=kw['font'],anchor=kw['anchor']))
        for kw in [dict(status='ok'),dict(value='W'*64),dict(value='Ж'*128,redirect=True)]:
            page=t.ListPage(u,'Сеть',1)
            texts.clear()
            with patch.object(ImageDraw.ImageDraw,'text',record):
                page.item(0,'x','Очень длинная строка состояния',**kw)
            self.assertEqual(len(texts),2)
            self.assertLess(texts[0][2],texts[1][0]-5)

    def test_scroll_by_key_and_hit(self):
        items=pref.settings_rows(dict(icons=True,transition=True),'Гости','Авто',100)
        self.assertEqual(len({x[0] for x in items}),len(items))
        for pos in (-1,0,1,2,3,200):
            _,buttons=t.rows(u,'Настройки',items,pos,compact=True)
            index=max(0,min(pos,len(items)-3))
            self.assertEqual([k for k,_ in buttons[1:]],[x[0] for x in items[index:index+3]])

    def test_words(self):
        f=u.face(16,True)
        msg='Проверка прав доступа через панель'
        self.assertEqual(style.wrap_words(msg,f,296),['Проверка прав доступа через','панель'])
        word='Ш'*100
        self.assertEqual(''.join(style.wrap_words(word,f,296)),word)

    def test_reference_refuses_one_pixel(self):
        check_gate()

