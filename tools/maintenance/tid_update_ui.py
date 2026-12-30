"""TID local panel. Network I/O and transactions run outside the paint loop."""
from pathlib import Path
from update_preference import Preference,BetaPreference,beta_enabled,previous as previous_entry
from release_shared import TAG,version as numbers,is_beta
import subprocess,json,time
import re
from functools import lru_cache
from PIL import Image
import tid_ui as t
import lcd_engine as ui

BASE='https://github.com/timenti/TID-Guard/releases/tag/'
def link(release):
    version=release.get('tag',release.get('tag_name',''))
    if type(version)!=str or not TAG.fullmatch(version):
        raise ValueError('version required')
    if release.get('draft') is not False or release.get('prerelease') is not is_beta(version) or release.get('html_url')!=BASE+version:
        raise ValueError('unpublished or wrong release')
    return BASE+version
def title(tag):
    base,_,n=tag[1:].partition('-beta.')
    return base+(' Beta' if n else '')

def install_prompt(tag):
    return 'Установить',tag[1:].replace('-beta.',' Beta ')

def record(tag):
    return dict(tag=tag,draft=False,prerelease=is_beta(tag),html_url=BASE+tag)

BETA_PROMPT=('Возможны сбои','Получать бета-версии')
RETURN_PROMPT=('Стабильная версия','Установить ')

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
    v=4 if len(url.encode('ascii'))<=62 else 5 if len(url.encode('ascii'))<=84 else 6
    code=q.QRCode(v,q.QRErrorCorrectLevel.M)
    code.addData(url);code.make()
    n=code.getModuleCount()
    scale=164//(n+8)
    block=Image.new('1',(n+8,n+8),1)
    for y in range(n):
        for x in range(n):
            if code.isDark(y,x):block.putpixel((x+4,y+4),0)
    return block.resize(((n+8)*scale,)*2,Image.Resampling.NEAREST)
def commands(result,busy=False,prior=None):
    action={'available':'review','returnable':'restore'}.get(result,'check')
    return ('toggle','beta','notes')+(() if busy else (action,)+(('undo',) if prior else ()))

def screen(current,release=None,auto=False,focus=None,status='',result='',*,beta=False,pos=0,prior=None):
    tag=link(release).rsplit('/',1)[1] if release else current
    keys=commands(result,bool(status),prior)
    pos=max(0,min(pos,len(keys)-3))
    page=t.ListPage(ui,'Обновления',len(keys),pos,split=2-pos if pos<2 else None)
    for i,key in enumerate(keys[pos:pos+3]):
        if key in ('toggle','beta'):
            page.item(i,key,'Автообновление' if key=='toggle' else 'Бета-версии',
                      switch=auto if key=='toggle' else beta)
        elif key=='notes':
            text={'available':'Доступна','returnable':'Стабильная','current':'Установлена'}.get(result,'Версия')
            if status:text=status
            if result=='failed':text='Ошибка'
            page.item(i,key,text,value=title(tag),redirect=True,
                      value_tone=t.RED if result=='failed' else t.WHITE)
        elif key=='undo':
            page.item(i,key,'Вернуться на',value=title(prior),redirect=True,value_tone=t.WHITE)
        else:
            y=page.cell(i,key)
            caption={'review':'Обновить','restore':'Вернуться на '+title(tag)}.get(key,
                     'Повторить проверку' if result=='failed' else 'Проверить обновления')
            ui.label(page.d,ui.face,160,y,caption,286,17,True,t.WHITE,'m')
    return page.finish(focus)

def notes(release,focus=None):
    url=link(release)
    tag=url.split('/')[-1]
    im,d=ui.surface()
    t.put(im,'back',25,20)
    base,_,n=tag[1:].partition('-beta.')
    ui.label(d,ui.face,76,50 if n else 62,'TID Guard',140,17,False,t.MUTED,'m')
    ui.label(d,ui.face,76,75 if n else 88,base,139,27,True,t.WHITE,'m')
    if n:ui.label(d,ui.face,76,100,'Beta '+n,139,17,False,t.WHITE,'m')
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
        if type(state)!=str or state not in (*LABELS,'current','available','returnable','installed','failed','deferred'):return {}
        age=time.time()-v['stamp']
        if age < -5 or (state in LABELS and age>540):return dict(state='failed')
        if state in ('current','available','returnable','deferred'):
            beta=beta_enabled(STATE)
            if v.get('beta',False) is not beta:return {}
            if state in ('available','returnable'):
                tag=v.get('tag')
                if not isinstance(tag,str) or not TAG.fullmatch(tag):return dict(state='failed')
                if is_beta(tag) and not beta:return {}
                if state=='returnable' and (beta or is_beta(tag)):return {}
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
    selection=enabled,beta_enabled(STATE)
    if _since is None or selection!=_policy:
        if selection!=_policy:_notice_due=0.
        _policy=selection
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

def old_panel_swipe(show,current):
    """0.9.3–8 pass the navigator through their nested show callback.
    Only adapt that exact callback. A missing input surface is never consent.
    """
    import inspect
    if not (numbers('v0.9.3')<=numbers(current)<=numbers('v0.9.8') and inspect.isfunction(show)
            and show.__qualname__=='update_settings.<locals>.show'):return
    env=inspect.getclosurevars(show).nonlocals
    if not all(name in env for name in ('nav','display','touch')):return
    from touch_ui import confirm
    return lambda title,subtitle:confirm(env['nav'],env['display'],env['touch'],ui,title,subtitle,True)

def run(options,current,manager,confirm=None):
    if confirm is None:confirm=old_panel_swipe(options,current)
    policy=Preference(STATE)
    previews=BetaPreference(STATE)
    waiting=None
    failed=False
    def launch(*args):
        return revision(),start(manager,*args),time.monotonic()+8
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
        tag=result.get('tag','') if mode in ('available','returnable') else current
        beta=previews.read()
        if mode=='available' and numbers(tag)<=numbers(current):tag,mode=current,'current'
        if mode=='returnable' and (beta or not is_beta(current) or numbers(tag)>=numbers(current)):
            tag,mode=current,'current'
        shown=record(tag)
        busy='Запуск…' if starting else LABELS.get(mode,'')
        ticket=previous_entry(STATE,current,beta)
        prior=ticket['before'] if ticket else None
        if mode=='returnable' and tag==prior:prior=None
        def draw(_ui,_title,_rows,pos,_tool,_empty,focus,_compact):
            return screen(current,shown,policy.read(),focus,busy,mode,beta=beta,pos=pos,prior=prior)
        draw.refresh_with_focus=bool(busy)
        draw.notice_tag=tag if mode=='available' and not busy else None
        choice=options('Обновления',[(k,'','') for k in commands(mode,bool(busy),prior)],
                       painter=draw,refresh=.65 if busy else 0)
        if choice=='back':return
        if busy:continue
        try:
            if choice=='toggle':
                policy.set_enabled(not policy.read())
            elif choice=='beta':
                if not beta and not (confirm and confirm(*BETA_PROMPT)):continue
                if previews.read()!=beta:continue
                previews.set_enabled(not beta)
                failed=False
                waiting=launch('check')
            elif choice=='notes':
                options('',[],painter=lambda *_:notes(shown))
            elif choice=='undo' and prior:
                if not confirm or not confirm('Предыдущая версия','Вернуться на '+prior[1:].replace('-beta.',' Beta ')):continue
                if before!=revision() or previews.read()!=beta or ticket!=previous_entry(STATE,current,beta):continue
                failed=False
                waiting=launch('undo',prior)
            elif choice in ('check','review','restore') and choice in commands(mode):
                if choice in ('review','restore'):
                    question=install_prompt(tag) if choice=='review' else (RETURN_PROMPT[0],RETURN_PROMPT[1]+title(tag))
                    if not confirm or not confirm(*question):continue
                if before!=revision() or previews.read()!=beta:continue
                failed=False
                if choice=='check':waiting=launch('check')
                else:waiting=launch('restore' if choice=='restore' else 'install',tag)
        except (OSError,ValueError):failed=True
