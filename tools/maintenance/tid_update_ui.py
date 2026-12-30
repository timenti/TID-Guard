"""TID local panel. Network I/O and transactions run outside the paint loop."""
from pathlib import Path
from update_preference import Preference
import subprocess,json,time
import re
from functools import lru_cache
from PIL import Image
import tid_ui as t
import lcd_engine as ui

BASE='https://github.com/timenti/TID-Guard/releases/tag/'
TAG=re.compile(r'v(?:0|[1-9]\d{0,3})(?:\.(?:0|[1-9]\d{0,3})){2}',re.ASCII)
def link(release):
    version=release.get('tag',release.get('tag_name',''))
    if type(version)!=str or not TAG.fullmatch(version):
        raise ValueError('stable version required')
    if release.get('draft') is not False or release.get('prerelease') is not False or release.get('html_url')!=BASE+version:
        raise ValueError('unpublished or wrong release')
    return BASE+version
def numbers(tag):return tuple(map(int,tag[1:].split('.')))

@lru_cache(maxsize=3)
def matrix(url):
    try:
        import qrcode
    except ImportError:
        return review_matrix(url)
    code=qrcode.QRCode(version=4,error_correction=qrcode.constants.ERROR_CORRECT_M,box_size=1,border=4)
    code.add_data(url)
    code.make(fit=True)
    pixels=code.make_image(fill_color='black',back_color='white').get_image().convert('1')
    return pixels.resize(((164//pixels.width)*pixels.width,)*2,Image.Resampling.NEAREST)
def review_matrix(url):
    from reportlab.graphics.barcode import qrencoder as q
    v=4 if len(url.encode('ascii'))<=62 else 5
    code=q.QRCode(v,q.QRErrorCorrectLevel.M)
    code.addData(url);code.make()
    n=code.getModuleCount()
    scale=164//(n+8)
    block=Image.new('1',(n+8,n+8),1)
    for y in range(n):
        for x in range(n):
            if code.isDark(y,x):block.putpixel((x+4,y+4),0)
    return block.resize(((n+8)*scale,)*2,Image.Resampling.NEAREST)
def screen(current,release=None,auto=False,focus=None,status='',result=''):
    im,d=t.header(ui,'Обновления')
    rows=[('back',t.BACK)]
    new=False
    if release:
        ver=link(release).rsplit('/',1)[1]
        new=numbers(ver)>numbers(current)
    t.group(d,42,121);t.rule(d,82,17)
    ui.label(d,ui.face,17,62,'Автообновление',209,17)
    t.toggle(im,280,62,auto)
    rows.append(('toggle',(2,42,317,81)))
    title='Доступна '+ver if new else 'Версия '+current
    if not new and not status:
        if result=='current':title=current+' · Актуальна'
        if result=='failed':title='Ошибка обновления'
    ui.label(d,ui.face,17,102,title,162,16,True,t.RED if result=='failed' and not status else t.WHITE)
    if new or release:
        ui.label(d,ui.face,280,102,'Что нового',108,15,False,t.MUTED,'r')
        t.arrow(d,298,102)
        rows.append(('notes',(2,83,317,121)))
    box=(3,128,316,170)
    if not status:rows.append(('review' if new else 'check',box))
    action='Обновить' if new else 'Проверить обновления'
    if result=='failed':action='Повторить проверку'
    focused=not status and focus==len(rows)-1
    ui.action_button(ui,d,box,status or action,primary=not status,focus=focused,enabled=not status)
    if not focused:ui.list_focus(im,rows,focus)
    return ui.check_frame(im),rows

def notes(release,focus=None):
    url=link(release)
    tag=url.split('/')[-1]
    im,d=ui.surface()
    t.put(im,'back',25,20)
    ui.label(d,ui.face,76,62,'TID Guard',140,17,False,t.MUTED,'m')
    ui.label(d,ui.face,76,88,tag,139,27,True,t.WHITE,'m')
    ui.label(d,ui.face,76,131,'Наведите камеру',145,15,False,t.MUTED,'m')
    ui.label(d,ui.face,76,150,'телефона',145,15,False,t.MUTED,'m')
    qr=matrix(url)
    im.paste(qr,(234-qr.width//2,86-qr.height//2))
    rows=[('back',t.BACK)]
    ui.list_focus(im,rows,focus)
    return ui.check_frame(im),rows

def settings_rows(original):
    rows=list(original)
    if any(row[0]=='updates' for row in rows):return rows
    return rows+[('updates','Обновления','updates')]

def install_icon():
    from PIL import ImageDraw
    art=t.sprites()
    if 'bupdates' in art:return
    icon=Image.new('RGBA',(240,240))
    d=ImageDraw.Draw(icon)
    d.rounded_rectangle((5,5,234,234),63,fill='#28282b',outline='#39393e',width=7)
    d.line([(120,44),(120,142)],fill=t.WHITE,width=16)
    d.line([(73,100),(120,147),(167,100)],fill=t.WHITE,width=16,joint='curve')
    d.line([(51,150),(51,182),(189,182),(189,150)],fill=t.WHITE,width=14,joint='curve')
    art['bupdates']=icon.resize((30,30),Image.Resampling.LANCZOS)


STATE=Path('/var/lib/tid-panel')
RESULT=STATE/'release-status.json'
IDLE=Path('/run/tid-release-idle')
AUTO=Preference(STATE) if STATE.is_dir() else None
LABELS={'checking':'Проверка…','loading':'Загрузка…','backup':'Резервная копия…','applying':'Обновление…','verifying':'Проверка служб…','returning':'Восстановление…'}
_since=_last=_check=_policy=None
_notice_due=0.
def read_result():
    try:
        v=json.loads(RESULT.read_bytes())
        if not isinstance(v,dict) or type(v.get('stamp')) is not int:return {}
        state=v.get('state')
        if type(state)!=str or state not in (*LABELS,'current','available','installed','failed','deferred'):return {}
        age=time.time()-v['stamp']
        if age < -5 or (state in LABELS and age>540):return dict(state='failed')
        if state=='available' and (not isinstance(v.get('tag'),str) or not TAG.fullmatch(v['tag'])):
            return dict(state='failed')
        return v
    except (OSError,ValueError):return {}
def start(manager,cmd,*args):
    unit='tid-release-notice' if cmd=='notice' else 'tid-release-task'
    return subprocess.Popen(['systemd-run','--unit='+unit,'--collect','--quiet','--no-block',
        '--property=RuntimeMaxSec=540s','/usr/bin/python3','-IBu',str(manager),cmd,*args],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def idle(now,clear,current,manager):
    global _since,_last,_check,_policy,_notice_due
    # The home loop is suspended inside submenus. A gap must not count as
    # five idle minutes, even if the last idle marker still exists.
    if _last is None or not 0<=now-_last<10:
        _since=None
        IDLE.unlink(missing_ok=True)
    _last=now
    if AUTO is None or not clear or not Path('/run/tid-usr/permit').is_file():
        _since=None
        IDLE.unlink(missing_ok=True)
        return
    enabled=AUTO.read()
    if _since is None or enabled!=_policy:
        _policy=enabled
        _since=now
        _check=None
    if not enabled:
        # Metadata only. Never leave an installation permission behind.
        IDLE.unlink(missing_ok=True)
        if now-_since>=60 and now>=_notice_due:
            _notice_due=now+3600
            recent=read_result()
            if not recent or time.time()-recent.get('stamp',0)>=86400:
                start(manager,'notice')
        return
    if now-_since<300:return
    if IDLE.is_symlink():return
    if IDLE.exists():IDLE.touch()
    else:
        with IDLE.open('xb') as f:f.write(b'idle')
    if _check is None or now>=_check:
        recent=read_result()
        _check=now+3600
        if not recent or recent.get('state') in ('available','deferred') or time.time()-recent.get('stamp',0)>=86400:
            start(manager,'auto')

def revision():
    try:
        st=RESULT.stat()
        return st.st_ino,st.st_mtime_ns
    except OSError:return None

def run(options,current,manager):
    policy=Preference(STATE)
    waiting=None
    failed=False
    while True:
        before=revision()
        result=read_result()
        starting=False
        if waiting:
            previous,process,deadline=waiting
            if previous!=before and result:
                waiting=None
            elif process.poll() not in (0,None) or time.monotonic()>=deadline:
                waiting=None
                failed=True
            else:starting=True
        if failed:result=dict(state='failed')
        mode=result.get('state','')
        tag=result.get('tag','') if mode=='available' else current
        if mode=='available' and numbers(tag)<=numbers(current):
            tag,mode=current,'current'
        record=dict(tag=tag,draft=False,prerelease=False,html_url=BASE+tag)
        try:link(record)
        except ValueError:record=None
        busy='Запуск…' if starting else LABELS.get(mode,'')
        def draw(*_):
            return screen(current,record,policy.read(),status=busy,result=mode)
        draw.refresh_with_focus=bool(busy)
        draw.notice_tag=tag if mode=='available' and record and not busy else None
        choice=options('Обновления',[(k,'','') for k,_ in draw()[1][1:]],painter=draw,refresh=.65 if busy else 0)
        if choice=='back':return
        if choice=='toggle':
            try:policy.set_enabled(not policy.read())
            except (OSError,ValueError):failed=True
            continue
        if choice=='notes' and record:
            options('',[],painter=lambda *_:notes(record))
        if not busy and choice in ('check','review'):
            if before!=revision():continue
            failed=False
            try:
                process=start(manager,*(['check'] if choice=='check' else ['install',tag]))
                waiting=(before,process,time.monotonic()+8)
            except OSError:failed=True
