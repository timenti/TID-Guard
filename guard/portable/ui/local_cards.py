"""Local-only Windows account cards. The display process is the sole client."""
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path
import sys

SERVER_ROOT = Path(__file__).resolve().parents[2] / 'server'
V5_ROOT = Path('/usr/local/libexec/timenti-nanokvm')
for candidate in (SERVER_ROOT, V5_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
from pc_unlock_v5 import CardVault as V5CardVault

ROOT = Path('/var/lib/tid-local-panel')
MAGIC = b'TID-LOCAL-1\0'
LIMIT = 32768
def _tid_pen(image):
    from lcd_engine import pen
    return pen(image)

class Locked(Exception):
    pass


def cipher(master, salt):
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not isinstance(master, str) or not 12 <= len(master) <= 128:
        raise Locked()
    kdf = Scrypt(salt=salt, length=32, n=65536, r=8, p=2)
    return AESGCM(kdf.derive(master.encode('utf-8')))


class Notebook:
    def __init__(self, host, root=ROOT):
        if not isinstance(host, str) or not re.fullmatch('[a-f0-9]{32}', host):
            raise Locked()
        root.mkdir(mode=0o700, exist_ok=True)
        if os.name == 'posix':
            info = root.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise Locked()
        self.path = root / (host + '.cards')
        self.context = MAGIC + host.encode('ascii')
        self.raw = self._read()
        self.secret = None
        self.rows = []

    def _read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
                         getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, 'rb') as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                raise Locked()
            if os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise Locked()
            return f.read(LIMIT+1)

    def open(self, master):
        from cryptography.exceptions import InvalidTag
        self.close()
        if self.raw is None:
            self.salt = secrets.token_bytes(16)
            self.secret = cipher(master, self.salt)
            return
        if not self.raw.startswith(MAGIC) or len(self.raw) < len(MAGIC)+44:
            raise Locked()
        blob = self.raw[len(MAGIC):]
        self.salt = blob[:16]
        key = cipher(master, self.salt)
        try:
            rows = json.loads(key.decrypt(blob[16:28], blob[28:], self.context))
        except (InvalidTag, ValueError, UnicodeError):
            raise Locked() from None
        self._validate(rows)
        self.rows, self.secret = rows, key

    @staticmethod
    def _validate(rows):
        if not isinstance(rows, list) or len(rows) > 8:
            raise Locked()
        names = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != {'login','password'}:
                raise Locked()
            for value in row.values():
                if not isinstance(value, str) or not value.isprintable() or not 1 <= len(value) <= 128:
                    raise Locked()
            name = row['login'].strip().casefold()
            if not name or name in names:
                raise Locked()
            names.add(name)

    def save(self, rows):
        self._validate(rows)
        if self.secret is None or self._read() != self.raw:
            raise Locked()
        nonce = secrets.token_bytes(12)
        plain = json.dumps(rows,ensure_ascii=False).encode('utf-8')
        blob = MAGIC + self.salt + nonce + self.secret.encrypt(nonce, plain, self.context)
        if len(blob)>LIMIT:
            raise Locked()
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix='.saving-')
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,self.path)
            if os.name == 'posix':
                directory = os.open(self.path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self.raw, self.rows = blob, list(rows)

    def close(self):
        self.secret = None
        self.rows = []


class V5Notebook:
    """Panel adapter for the device-bound V5 card store.

    The touchscreen is the enrollment surface. There is no second master
    password prompt because the card file is encrypted with the KVM-local
    device key and is never exposed to MCP or the web panel.
    """

    def __init__(self, host, root=ROOT):
        self._vault = V5CardVault(host, root)

    @property
    def path(self):
        return self._vault.path

    @property
    def rows(self):
        return self._vault.rows

    @property
    def raw(self):
        return self._vault.raw

    @property
    def secret(self):
        return self._vault.key if self._vault.opened else None

    def open(self):
        self._vault.open()

    def save(self, rows):
        if os.name != 'posix' or os.geteuid()!=0 or self._vault.root != ROOT:
            return self._vault.save(rows)
        import hashlib
        import nanokvm_control as control
        from pc_binding_v5 import carry_unchanged
        unchanged = [r['login'] for r in self._vault.rows if r in rows]
        previous = hashlib.sha256(self._vault.raw).hexdigest() if self._vault.raw else None
        with control.desktop_activity():
            self._vault.save(rows)
            carry_unchanged(ROOT,previous,hashlib.sha256(self._vault.raw).hexdigest(),
                            unchanged,control.atomic_json)

    def close(self):
        self._vault.close()


def card_frame(screen,login,password_set):
    from touch_ui import menu_frame,editor_heading,SAVE
    from tid_ui import group,rule,arrow,label,badge
    from touch_ui import BACK
    from PIL import Image,ImageDraw
    from lcd_engine import canvas
    image=canvas()
    pen=_tid_pen(image)
    buttons=[('back',BACK)]
    group(pen,46,169)
    for i,(tag,title,icon,detail) in enumerate([
        ('login','Имя учётной записи','person',login or 'Как на экране входа'),
        ('password','ПИН или пароль','key','••••••••' if password_set else 'Нажмите для ввода')]):
        start=46+i*62
        if i:rule(pen,start)
        badge(image,pen,icon,27,start+30,'white')
        label(pen,screen.face,52,start+20,title,228,17,True)
        label(pen,screen.face,52,start+43,detail,227,14,False,'#b4b4ba','l',True)
        arrow(pen,296,start+30)
        buttons.append((tag,(3,start,315,start+61)))
    editor_heading(screen,pen,'Вход на ПК',active=bool(login and password_set))
    buttons.insert(1,('save',SAVE))
    return image,buttons


class Cancelled(Exception):
    pass


def edit_alias(value,display,touch,nav,screen):
    return accounts(None,display,touch,nav,screen,initial=value)


def accounts(host, display, touch, nav, screen, *, initial=''):
    from PIL import Image
    from panel import Gesture
    from touch_ui import slide_frame
    from touch_ui import BACK, header, button, glyph, short
    book = None

    def wait(im, buttons, slide=None):
        touch.rearm()
        view = object()
        nav.reset(view,time.monotonic(),delay=.12)
        gesture = Gesture(time.monotonic()+.12)
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            if slide:im=slide(gesture.x)
            result=nav.action(display,touch,gesture,buttons,screen,view,im,.22,False)
            im=None
            if result:return result
        raise Cancelled()

    def enter(prompt,masked=True,initial=''):
        from keyboard_ui import edit
        return edit(display,touch,nav,screen,prompt,masked,initial,
                    48 if host is None else 128,cancel=Cancelled)

    def notice(label):
        screen.feedback(display,label,(),seconds=1)

    def confirm(title,who):
        return wait(None,[('slide',(0,109,80,172))],
                    lambda x:slide_frame(screen,title,who,x,False))=='slide'

    def link(name):
        if wait(None,[('slide',(0,61,87,150))],
                lambda x:slide_frame(screen,name,'Откройте пустое поле ПИН',x,True,
                                     action='Привязать'))!='slide':
            return
        display.show(screen.notice('Проверяем вход',()))
        from pc_access_v5 import Refuse
        from pc_binding_v5 import approve
        try:
            approve(host['id'],name)
        except Refuse as exc:
            reason=str(exc)
            label={
                'console_account_unconfirmed':'Войдите и нажмите Win+L',
                'account_mismatch':'Проверьте имя в Windows',
                'account_unreadable':'Имя не распознано',
                'other_card_bound':'Уже есть привязка',
                'console_changed':'Сеанс изменился',
                'console_unavailable':'Нет связи с Windows',
            }.get(reason,'Откройте поле ПИН')
            notice(label)
            return
        except (ValueError,OSError,KeyError,TypeError):
            notice('Привязка не выполнена')
            return
        notice('Вход настроен')

    def menu(caption,items):
        im,d=header(screen,caption)
        buttons=[('back',BACK)]
        symbols={'new':'add','edit':'edit','bind':'key','delete':'trash','next':'right'}
        for i,(tag,label) in enumerate(items):
            h=42 if len(items)>2 else 62
            top=46+h*i
            rect=(5,top,314,top+h-5)
            y=(rect[1]+rect[3])//2
            color='#ff948e' if tag=='delete' else 'white'
            from lcd_engine import action_surface
            action_surface(d,rect)
            glyph(d,symbols.get(tag,'person'),31,y,color)
            d.text((55,y-1),short(screen,label,222,16,True),anchor='lm',font=screen.face(16,True),fill=color)
            if tag!='next':glyph(d,'right',292,y,'#b3b4ba')
            buttons.append((tag,rect))
        return wait(im,buttons)

    def card(index):
        new=index==len(book.rows)
        item=dict(login='',password='') if new else dict(book.rows[index])
        while True:
            result=wait(*card_frame(screen,item['login'],bool(item['password'])))
            if result=='back':return
            if result=='save':
                if not item['login'] or not item['password']:
                    notice('Заполните оба поля')
                    continue
                if any(i!=index and r['login'].casefold()==item['login'].casefold()
                       for i,r in enumerate(book.rows)):
                    notice('Имя уже есть')
                    continue
                if not new and book.rows[index]==item:
                    return
                updated=book.rows[:]
                updated[index:index+1]=[item]
                book.save(updated)
                link(item['login'])
                return
            value=enter('Имя учётной записи' if result=='login' else 'ПИН или пароль',result=='password',
                        item['login'] if result=='login' else '')
            if value is not None:item[result]=value

    try:
        if host is None:
            value=enter('Имя ПК',False,initial)
            if value is not None and len(value)>48:
                notice('До 48 символов')
                return None
            return value
        book=V5Notebook(host['id'])
        book.open()
        if not book.rows:
            card(0)
            if not book.rows:return
        page=0
        while True:
            entries=[(str(i),r['login']) for i,r in enumerate(book.rows)]
            if len(entries)<8:entries.append(('new','Добавить запись'))
            page=min(page,(len(entries)-1)//2)
            buttons=entries[page*2:page*2+2]
            if len(entries)>2:buttons.append(('next','Дальше'))
            pick=menu(host.get('alias') or host['name'],buttons)
            if pick=='back':return
            if pick=='next':
                page=(page+1)%((len(entries)+1)//2)
                continue
            if pick=='new':
                card(len(book.rows))
                continue
            index=int(pick)
            name=book.rows[index]['login']
            choice=menu(name,[('bind','Привязать к Windows'),('edit','Изменить'),('delete','Удалить запись')])
            if choice=='edit':card(index)
            elif choice=='bind':link(name)
            elif choice=='delete' and confirm('Удалить запись?',name):
                book.save(book.rows[:index]+book.rows[index+1:])
    except Cancelled:
        pass
    except (Locked,ValueError,TypeError):
        notice('Записи не открыты')
    except (ImportError,OSError,MemoryError):
        notice('Записи недоступны')
    finally:
        if book is not None:book.close()
        nav.image=None
        from lcd_engine import canvas
        display.show(canvas())
