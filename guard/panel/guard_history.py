"""Guard-only history. No request bodies, tokens, cookies or typed input."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import ipaddress, os, sqlite3, time, unicodedata, sys
from contextlib import closing

FILE=Path('/var/lib/timenti-session-guard/tid-events.sqlite')
MSK=timezone(timedelta(hours=3))
END={'logout':'Выход','replaced':'Смена сеанса','shutdown':'Остановка Guard','revoked':'Отзыв доступа',
     'expired':'Истекло время','password_changed':'Смена пароля','disconnected':'Разрыв связи'}
def clean(s):
    return ''.join(c for c in str(s) if unicodedata.category(c)[0]!='C' and c not in '\u2028\u2029|')[:128] or '—'
def page(file=FILE,before=0,limit=120):
    with closing(sqlite3.connect(file.as_uri()+'?mode=ro',uri=True,timeout=.3)) as db:
        return db.execute('SELECT id,stamp,kind,who,role,ip,note FROM events WHERE id<? ORDER BY id DESC LIMIT ?',
                          (before or 2**63-1,limit)).fetchall()

class History:
    def import_files(self, rows):
        labels = {
            's3_ok': ('S3','Запрос выполнен'), 's3_denied': ('S3','Отказ в доступе'),
            'share_ok': ('Storage','Скачивание по ссылке'),
            'mode_off': ('S3','Доступ выключен'), 'mode_read': ('S3','Только чтение'),
            'mode_full': ('S3','Полный доступ'),
        }
        if not isinstance(rows,list) or not rows or len(rows)>512:
            return
        with closing(sqlite3.connect(self.file,timeout=.3)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS file_cursor (id INTEGER PRIMARY KEY, last INTEGER)')
            db.execute('BEGIN IMMEDIATE')
            state=db.execute('SELECT last FROM file_cursor WHERE id=1').fetchone()
            last=state[0] if state else 0
            # The cursor covers the entire batch, even when events arrive out of order.
            entries=(row for row in rows if isinstance(row,list) and len(row)==3 and type(row[0]) is int)
            for entry in sorted(entries,key=lambda row:row[0]):
                seq,stamp,label=entry
                if (type(seq) is not int or not last<seq<2**63 or type(stamp) is not int
                        or not 0<stamp<4102444800 or not isinstance(label,str) or label not in labels):
                    continue
                kind,note=labels[label]
                when=datetime.fromtimestamp(stamp,MSK).strftime('%d.%m.%Y %H:%M:%S')
                who='Владелец' if label.startswith('mode_') else '—'
                db.execute('INSERT INTO events(stamp,kind,who,role,ip,note,main) VALUES(?,?,?,?,?,?,0)',
                           (when,kind,who,'—','—',note))
                last=seq
            if not state or state[0]!=last:
                db.execute('INSERT OR REPLACE INTO file_cursor VALUES(1,?)',(last,))
                db.execute('DELETE FROM events WHERE main=0 AND id<=(SELECT id FROM events WHERE main=0 ORDER BY id DESC LIMIT 1 OFFSET 5000)')

    def __init__(self,file=FILE):
        self.file=file
        self.last={}
        self.failed=False
        fd=os.open(file,os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:raise PermissionError('event file mode')
        finally:os.close(fd)
        with closing(sqlite3.connect(file)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,stamp,kind,who,role,ip,note,main INTEGER)')
            db.execute('CREATE INDEX IF NOT EXISTS group_idx ON events(main,id)')
            state=db.execute('SELECT kind FROM events WHERE main=1 ORDER BY id DESC LIMIT 1').fetchone()
        self.write('Запуск',note='Предыдущий сеанс прерван' if state and state[0]=='Вход' else 'Guard')
    def write(self,kind,ch=None,note='',source=None,minor=False):
        now=time.monotonic()
        if minor and now-self.last.get(kind,-60)<30:return
        try:
            pr=getattr(ch,'principal',None)
            try:ip=str(ipaddress.ip_address(source or getattr(ch,'source',None)))
            except ValueError:ip='—'
            who=clean(getattr(pr,'username','—'))
            role={'owner':'Владелец','guest':'Гость'}.get(getattr(pr,'role',None),'—')
            if kind=='Выход':
                started = getattr(ch, 'authorized_at', None)
                note = END.get(note, 'Завершён')
                if isinstance(started, (float, int)):
                    note += ' · ' + str(max(0, int(now-started))) + ' с'
            stamp=datetime.now(MSK).strftime('%d.%m.%Y %H:%M:%S')
            main=int(not minor)
            with closing(sqlite3.connect(self.file,timeout=.3)) as db,db:
                db.execute('INSERT INTO events(stamp,kind,who,role,ip,note,main) VALUES(?,?,?,?,?,?,?)',
                           (stamp,kind,who,role,ip,clean(note),main))
                if db.execute('SELECT last_insert_rowid()').fetchone()[0]%128==0:
                    for part,cap in [(1,50000),(0,5000)]:
                        db.execute('DELETE FROM events WHERE main=? AND id<=(SELECT id FROM events WHERE main=? ORDER BY id DESC LIMIT 1 OFFSET ?)',(part,part,cap))
            if minor:self.last[kind]=now
            self.failed=False
        except (OSError,ValueError,sqlite3.Error,OverflowError):
            if not self.failed:print('TID event storage unavailable',file=sys.stderr,flush=True)
            self.failed=True

def record(g,*a,**kw):
    if getattr(g,'history',None):g.history.write(*a,**kw)
