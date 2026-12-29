"""Fictional panel fixtures for calendar, detail and encoder checks."""
from pathlib import Path
from datetime import datetime
import sqlite3,tempfile
from contextlib import closing
from unittest.mock import patch
import journal_ui as j
from touch_ui import Timeline

def seed(file,events):
    with closing(sqlite3.connect(file)) as db,db:
        db.execute('CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,stamp,kind,who,role,ip,note,main INTEGER)')
        db.executemany('INSERT INTO events(stamp,kind,who,role,ip,note,main) VALUES(?,?, "Алексей","Гость","192.0.2.1","Событие журнала",1)',events)

def render(rev,u):
    original=rev.group
    rev.group='11-journal'
    with tempfile.TemporaryDirectory() as tmp:
        f=Path(tmp)/'demo.db'
        now=datetime(2026,12,27,18,42,tzinfo=j.ZONE)
        def panel(key,mode='events',p='',offset=0,asc=False,focus=True):
            view=j.Browser(f)
            view.ascending=asc
            view.stack=[(mode,p,{})]
            with patch.object(j,'datetime',wraps=datetime) as clock:
                clock.now.return_value=now
                title,rows,tool=view.view()
            def draw(index):
                return j.paint(u,title,rows,offset,tool,'Ошибка чтения' if view.index.failed else 'Пока нет событий',
                               index,True,index=view.index,ascending=asc)
            rev.variants(key,draw,focus)
        panel('error',focus=False)
        seed(f,[])
        panel('empty',focus=False)
        events=[('15.12.2024 12:45:00','Запуск'),('31.12.2025 23:59:59','Выход'),
            ('01.01.2026 00:00:00','Запуск'),('03.03.2026 09:00:00','Сеанс завершён'),
            ('09.12.2026 22:41:06','Ошибка входа'),('26.12.2026 22:41:06','Вход'),
            ('27.12.2026 00:20:09','Вход'),('27.12.2026 14:02:12','Разрыв связи'),
            ('27.12.2026 18:41:08','Открыт новый сеанс'),('27.12.2026 18:41:08','Снимок экрана'),
            ('27.12.2026 18:42:11','Смена монитора'),('27.12.2026 13:15:10','Разрыв соединения с устройством')]
        seed(f,events)
        panel('latest')
        panel('oldest',asc=True,focus=False)
        panel('date','group')
        panel('years','group',offset=2,focus=False)
        panel('months','group','2026')
        panel('days','group','202612')
        panel('hours','group','20261227')
        panel('hours-asc','group','20261227',offset=2,asc=True,focus=False)
        panel('events','events','2026122718')
        panel('day','events','20261227',offset=2,focus=False)
        ids=j.Journal(f).selection('2026122718')
        detail=Timeline(f,ids,1)
        rev.add('detail',detail.paint(u,None))
        seed(f,[('27.12.2026 18:%02d:%02d'%(i//30,i%30),'Storage') for i in range(90)])
        panel('minutes','group','2026122718')
        panel('minute','events','202612271801',focus=False)
        seed(f,[('n/a','Запуск')])
        panel('undated','events','?',focus=False)
    rev.group=original
