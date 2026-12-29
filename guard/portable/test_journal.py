"""Panel renderer, wheel and touch checks with a temporary local event store."""
from test_r25 import ut,Path,patch,NS,u,C
import sys
sys.path[:0]=[str(C/'panel'),str(C/'panel/apps/Guard')]
from audit_journal import seed
import journal_ui as j
import time, tempfile, sqlite3
from touch_ui import Timeline
from contextlib import closing
from PIL import Image,ImageChops

class JournalTest(ut.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file=Path(tmp.name)/'history.db'
        seed(self.file,[('31.12.2025 23:59:59','Вход'),('01.01.2026 10:01:01','Выход'),
                        ('01.01.2026 10:01:01','Запуск'),('01.01.2026 00:01:10','S3'),
                        ('29.02.2024 12:00:00','Storage'),('29.02.2025 14:25:00','Ошибка')])

    def test_calendar(self):
        self.assertEqual(Path(j.__file__).parent,C/'panel')
        index=j.Journal(self.file)
        self.assertEqual(index.buckets(''),[('2026',3),('2025',1),('2024',1),('?',1)])
        self.assertEqual(index.buckets('20260101',True),[('2026010100',1),('2026010110',2)])
        self.assertEqual(list(index.selection('20260101')),[3,2,4])
        self.assertEqual(list(index.selection('',True)),[6,5,1,4,2,3])
        self.assertEqual(list(index.selection('?')),[6])
        self.assertEqual(j.periods(index,'',False,j.datetime(2026,1,1))[:2],
             [(('group','20260101'),'Сегодня',3),(('group','20251231'),'Вчера',1)])
        self.assertEqual(j.moment('2024-02-29 12:00:00'),20240229120000)
        for s in [None,'','31.04.2024 18:25:00','01.01.2026 24:00:00','xx.01.2026 12:00:00']:
            self.assertEqual(j.moment(s),0)

    def test_busy_hour(self):
        seed(self.file,[('01.01.2026 10:59:59','Событие')]*58)
        a=j.Journal(self.file)
        self.assertIn((('events','2026010110'),'10:00 – 10:59',60),j.periods(a,'20260101',False))
        seed(self.file,[('01.01.2026 10:07:45','Другое')])
        a.reload()
        self.assertEqual(j.periods(a,'2026010110',False)[0],(('events','2026010110'),'Весь час',61))
        self.assertEqual(len(a.selection('202601011059')),58)
        self.assertEqual(a.buckets('2026010110')[1],('202601011007',1))

    def test_stale_and_readonly(self):
        missing=self.file.parent/'missing'
        self.assertTrue(j.Journal(missing).failed)
        self.assertFalse(missing.exists())
        a=j.Journal(self.file)
        self.assertRaises(ValueError,a.visible,a.ids)
        with a.open() as db:
            with self.assertRaises(sqlite3.OperationalError):db.execute('DELETE FROM events')
        detail=Timeline(self.file,a.selection('2026010110'),1)
        with closing(sqlite3.connect(self.file)) as db,db:db.execute('DELETE FROM events WHERE id=2')
        detail.reload()
        self.assertIsNone(detail.row)
        self.assertEqual(list(detail.ids),[3,2])
        detail.move(-1)
        self.assertEqual(detail.row[0],3)
        self.assertEqual(Timeline(self.file).row[0],3)

    def test_writer_keeps_selection_and_repaints_in_place(self):
        b=j.Browser(self.file)
        position={'Журнал':2,('wheel','Журнал'):3}
        b.stack[-1]=('events','',position.copy())
        before=b.view()[1]
        index=b.index
        selected=before[2:5]
        with closing(sqlite3.connect(self.file)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.assertEqual(index.visible(selected),{})
            self.assertEqual(index.page_error,'Журнал занят')
            self.assertEqual(index.redraw(),0)
            index.reload()
            self.assertTrue(index.failed)
            self.assertEqual(before,b.view()[1])
            db.rollback()
        with patch.object(j.time,'monotonic',return_value=index.retry_at+1):
            self.assertEqual(index.redraw(),1)
            self.assertEqual(index.redraw(),1)
        self.assertEqual(len(index.visible(selected)),3)
        self.assertFalse(index.page_error)
        self.assertEqual(b.stack[-1][2],position)
        index.reload()
        self.assertFalse(index.failed)

    def test_initial_busy_retry_is_bounded(self):
        with closing(sqlite3.connect(self.file)) as db:
            db.execute('BEGIN EXCLUSIVE')
            for busy in (True,False):
                b=j.Browser(self.file)
                self.assertTrue(b.index.busy)
                if not busy:db.rollback()
                with patch.object(j,'choose_row',side_effect=['refresh','back']) as pick:
                    b.run(NS(last=time.monotonic()),None,None,None)
                self.assertEqual([x.kwargs['refresh'] for x in pick.call_args_list],[.45,0])
                self.assertEqual(b.index.busy,busy)
                self.assertEqual(bool(b.index.ids),not busy)

    def exercise(self,browser,actions):
        import touch_ui
        now=[500.]
        def clock():return now[0]
        steps=iter(actions)
        nav=NS(last=clock(),reset=lambda *a:None)
        def read(*a):
            if nav.navigation.next is not None:
                now[0]+=a[-1]+.00001
                return [],[]
            now[0]+=.15
            nav.last=clock()
            action=next(steps)
            if isinstance(action,tuple):
                x,y,*to=action
                return [('down',x,y,clock()-.04),('up',x,to[0] if to else y,clock())],[]
            return [],[action]
        nav.read=read
        with patch.object(touch_ui.time,'monotonic',clock):
            return browser.run(nav,NS(show=lambda im:self.assertEqual(im.size,(320,172))),NS(rearm=lambda:None),u)

    def test_touch_and_back(self):
        b=j.Browser(self.file)
        with patch.object(j,'datetime',wraps=j.datetime) as clock:
            clock.now.return_value=j.datetime(2026,2,1)
            t=self.exercise(b,[(220,20),(90,62),(90,62),(90,62),(90,106),(90,106)])
            self.assertEqual(t.row[0],2)
            self.assertEqual(b.stack[-1][1],'2026010110')
            t.reload()
            self.assertEqual(t.row[0],2)
            t.move(90)
            self.assertEqual(t.row[0],2)
            t=self.exercise(b,[(24,19),(90,62),(90,148)])
            self.assertEqual(t.row[0],4)
            self.assertEqual(b.stack[-1][1],'20260101')
            self.assertIsNone(self.exercise(b,[(24,20)]*6))
            self.assertFalse(b.stack)

    def test_encoder_sort_and_refresh(self):
        b=j.Browser(self.file)
        t=self.exercise(b,[1,1,'click'])
        self.assertEqual(t.row[0],2)
        self.assertEqual(self.exercise(b,['click']).row[0],2)
        seed(self.file,[('31.01.2026 09:00:00','Сеанс')])
        self.assertEqual(self.exercise(b,[(130,59,132),(60,61)]).row[0],7)
        self.assertEqual(self.exercise(b,[(295,20),(60,61)]).row[0],6)
        self.assertTrue(b.ascending)

    def test_icon_symmetry_and_dwell(self):
        import motion,activity
        for module in (motion,activity):
            self.assertEqual(Path(module.__file__).parent,C/'panel')
        for phase in range(48):
            undo=motion.glyph('undo',phase,'',150)
            redo=motion.glyph('redo',phase,'',150)
            self.assertIsNone(ImageChops.difference(undo.transpose(Image.Transpose.FLIP_LEFT_RIGHT),redo).getbbox())
        for code in ('undo','redo'):
            def frame(seconds,code=code):return activity.animated_icon(code,seconds,'',150).tobytes()
            self.assertEqual(frame(0),frame(1.799))
            self.assertEqual(frame(.75),frame(1.45))
            self.assertNotEqual(frame(0),frame(.75))
