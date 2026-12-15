"""Local-only Windows account cards. The display process is the sole client."""
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path

ROOT = Path('/var/lib/tid-local-panel')
MAGIC = b'TID-LOCAL-1\0'
LIMIT = 32768
LETTERS = ('abcdefghijklmno', 'pqrstuvwxyz@.-_', 'абвгдеёжзийклмно',
           'прстуфхцчшщъыьэюя', '0123456789 +@.-_',
           '!\"#$%&\'()*+,/:;<=>', '?@[\\]^' + chr(96) + '{|}~_-%.')
PAGES = ('abc', 'p–z', 'абв', 'п–я', '123', '#!?', '{}')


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


def keyboard_frame(page, upper, prompt, value, masked, face):
    from PIL import Image, ImageDraw
    im = Image.new('RGB',(320,172),'black')
    d = ImageDraw.Draw(im)
    keys = []
    def button(tag, label, rect, light=False, accent=False):
        x,y,u,v = rect
        d.rounded_rectangle(rect,8,fill='#f7f7f8' if light else '#333338' if accent else '#1b1b1f')
        d.text(((x+u)//2,(y+v)//2-1),label,font=face(14 if len(label)>1 else 18,light),
               fill='black' if light else 'white',anchor='mm')
        keys.append((tag,rect))
    shown = '•'*min(len(value),13) if masked else value[-16:]
    shown = shown or prompt
    f = face(14,False)
    while shown and f.getlength(shown)>178:
        shown = shown[1:]
    d.text((6,16),shown,font=f,anchor='lm',fill='white' if value else '#c2c2ca')
    d.text((210,16),str(len(value)),font=face(12,False),anchor='rm',fill='#acacb0')
    button('back','Отмена',(222,1,317,31))
    chars = LETTERS[page].upper() if upper else LETTERS[page]
    for i,ch in enumerate(chars):
        x,y=3+(i%6)*53,35+(i//6)*33
        button(ch,'проб.' if ch==' ' else ch,(x,y,x+48,y+29))
    for i,(tag,label) in enumerate([('layout',PAGES[(page+1)%len(PAGES)]),('upper','АБ' if upper else 'Аа'),
                                     ('erase','←'),('save','Готово')]):
        x=3+i*79
        button(tag,label,(x,135,x+76,170),tag=='save' or (tag=='upper' and upper),True)
    return im,keys


class Cancelled(Exception):
    pass


def edit_alias(value,display,touch,nav,screen):
    return accounts(None,display,touch,nav,screen,initial=value)


def accounts(host, display, touch, nav, screen, *, initial=''):
    from PIL import Image, ImageDraw
    from panel import Gesture
    from touch_ui import slide_frame
    from desk import key, text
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
        value=initial
        page=0
        upper=False
        while True:
            result=wait(*keyboard_frame(page,upper,prompt,value,masked,screen.face))
            if result=='back':return None
            if result=='save':return value if masked else value.strip()
            if result=='erase':value=value[:-1]
            elif result=='layout':page=(page+1)%len(LETTERS)
            elif result=='upper':upper=not upper
            elif len(result)==1 and len(value)<128:value+=result

    def notice(label):
        display.show(screen.notice(label,()))
        time.sleep(1)

    def confirm(title,who):
        return wait(None,[('slide',(0,109,80,172))],
                    lambda x:slide_frame(screen,title,who,x,False))=='slide'

    def menu(caption,items,back='Назад'):
        im=Image.new('RGB',(320,172),'black')
        d=ImageDraw.Draw(im)
        text(d,8,21,caption,205,18,bold=True)
        buttons=[('back',(222,1,316,41))]
        key(d,buttons[0][1],back,False)
        for i,(tag,label) in enumerate(items):
            rect=(4,45+42*i,315,83+42*i)
            d.rounded_rectangle(rect,11,fill='#1d1d21' if tag!='save' else '#fafafa')
            if tag in ('save','new'):
                d.text((159,64+42*i),label,anchor='mm',fill='black' if tag=='save' else 'white',font=screen.face(16,True))
            elif tag in ('login','password'):
                name,value=label.split('   ·   ',1)
                text(d,16,64+42*i,name,86,16,'white',True)
                text(d,112,64+42*i,value,187,15,'#c7c7cd')
            else:
                text(d,16,64+42*i,label,283,16,'#ff9494' if tag=='delete' else 'white',True)
            buttons.append((tag,rect))
        return wait(im,buttons)

    def unlock():
        new=book.raw is None
        if new:
            im=Image.new('RGB',(320,172),'black')
            d=ImageDraw.Draw(im)
            d.text((160,24),'Защита записей',anchor='mm',fill='white',font=screen.face(21,True))
            d.text((160,61),'Задайте пароль для записей',anchor='mm',fill='white',font=screen.face(17,False))
            d.text((160,89),'От 12 символов · Без восстановления',anchor='mm',fill='#aaaab3',font=screen.face(14,False))
            actions=[('back',(4,117,154,168)),('go',(161,117,315,168))]
            for (tag,r),label in zip(actions,['Назад','Продолжить']):key(d,r,label,False)
            if wait(im,actions)!='go':return
        master=enter('Пароль для записей')
        if master is None:return
        if new:
            if len(master)<12:
                notice('Нужно от 12 символов')
                return
            repeat=enter('Повторите пароль защиты')
            if repeat is None:return
            if repeat!=master:
                notice('Пароли различаются')
                return
            del repeat
        display.show(screen.notice('Сохраняем' if new else 'Открываем записи',()))
        book.open(master)
        del master
        return True

    def card(index):
        new=index==len(book.rows)
        item=dict(login='',password='') if new else dict(book.rows[index])
        while True:
            buttons=[('login','Логин   ·   '+(item['login'] or 'Введите имя')),
                     ('password','Пароль   ·   '+('••••••••' if item['password'] else 'Введите пароль')),
                     ('save','Сохранить')]
            result=menu('Аккаунт Windows',buttons)
            if result=='back':return
            if result=='save':
                if not item['login'] or not item['password']:
                    notice('Заполните оба поля')
                    continue
                if any(i!=index and r['login'].casefold()==item['login'].casefold()
                       for i,r in enumerate(book.rows)):
                    notice('Имя уже есть')
                    continue
                updated=book.rows[:]
                updated[index:index+1]=[item]
                if book.secret is None and not unlock():continue
                book.save(updated)
                return
            value=enter('Логин' if result=='login' else 'Пароль Windows',result=='password',
                        item['login'] if result=='login' else '')
            if value is not None:item[result]=value

    try:
        if host is None:
            value=enter('Имя ПК',False,initial)
            if value is not None and len(value)>48:
                notice('До 48 символов')
                return None
            return value
        book=Notebook(host['id'])
        if book.raw is not None and not unlock():return
        page=0
        while True:
            entries=[(str(i),r['login']) for i,r in enumerate(book.rows)]
            if len(entries)<8:entries.append(('new','Добавить аккаунт'))
            page=min(page,(len(entries)-1)//2)
            buttons=entries[page*2:page*2+2]
            if len(entries)>2:buttons.append(('next','Дальше  ›'))
            pick=menu(host.get('alias') or host['name'],buttons,'Закрыть')
            if pick=='back':return
            if pick=='next':
                page=(page+1)%((len(entries)+1)//2)
                continue
            if pick=='new':
                card(len(book.rows))
                continue
            index=int(pick)
            name=book.rows[index]['login']
            choice=menu(name,[('edit','Изменить'),('delete','Удалить запись')])
            if choice=='edit':card(index)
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
        display.show(Image.new('RGB',(320,172),'black'))
