"""Local contact sheets from the production renderer. Only synthetic data."""
from pathlib import Path
import ast,sys,os,base64,io,html,types,json
from PIL import Image,ImageFont
from functools import lru_cache

root=Path(__file__).resolve().parent
sys.path[:0]=[str(root),str(root/'apps/Guard')]
if os.name=='nt':sys.modules.setdefault('fcntl',types.SimpleNamespace())
from keyboard_ui import Editor
from local_cards import card_frame
import activity as a,clockface,touch_ui
from test_lcd import font
ui=types.SimpleNamespace(face=font)
realtype=ImageFont.truetype
def fonts(name,size,*args,**kw):
    if str(name).startswith('C:/Windows/Fonts/segoeui'):
        name=str(Path(os.environ['LCD_FONTS'])/('DejaVuSans-Bold.ttf' if 'segoeuib' in str(name) else 'DejaVuSans.ttf'))
    return realtype(name,size,*args,**kw)
ImageFont.truetype=fonts
out=Path(sys.argv[1])
out.mkdir(exist_ok=True)
def tiles(ims,w=2):
    o=Image.new('RGB',(w*336+4,188*((len(ims)+w-1)//w)+4),'#212226')
    for i,im in enumerate(ims):o.paste(im,(10+336*(i%w),10+188*(i//w)))
    return o
def kb(mode):
    ed=Editor('Имя учётной записи',mode in ('num','sym','ext'),'Alex' if mode=='en' else 'Алексей' if mode=='ru' else '1234' if mode=='num' else '')
    ed.mode=mode
    if mode=='ru':ed.lang='ru'
    if mode in ('sym','ext'):ed.prompt='ПИН или пароль'
    return ed.frame(font)[0]
def sample(code,t,group=''):
    if code in ('blocked','restored','fault'):return a.isolation(font,code,t)
    if code in ('up','down','stop','upload','download'):
        up=code in ('up','upload')
        done=code in ('upload','download','stop')
        row=dict(up=up,who='Алексей' if up else 'Ноутбук Z13',device='' if up else 'sample',
                 lcd_ref='example' if up else '',path='Фото/Лето/Море.jpg' if not up else 'Работа/Проект/Эскиз.png',
                 finished=done,total=1000,done=551 if code=='stop' else 1000 if done else int(90+min(1,t/2.1)*850))
        return a.transfer(font,row,t)
    if code=='guest':
        return a.render(font,code,'Guard',t,title='Гостевой запрос',detail='192.0.2.1',button='Ждать повторного запроса')
    if code=='request':
        return a.render(font,code,'Guard',t,title='Сброс пароля',detail='Проверьте данные запроса',button='Проверить')
    if code in ('pair','pair_phone'):
        phone=code=='pair_phone'
        return a.render(font,'pair','iPhone' if phone else 'Ноутбук Z13',t,device_kind='phone' if phone else 'windows',
                        title='Запрос подключения',detail='Проверьте доступ',button='Проверить')
    linked=code in ('in','keys','click','storage','folder','rename','delete','purge','preview','cancel','invite','entry','password','security','network','terminal','script','stream','update','settings','unlink','monitor','reboot')
    actor='Алексей' if linked or code=='out' else 'MCP' if code in a.MCP else 'Система'
    if code in ('usb','lost','on','off'):actor='ПК с KVM'
    if code in ('s3','s3_off','read','full','s3_deny'):actor='S3'
    if code in ('claim','close','trust','forget','disk','access','approve'):
        actor='Ноутбук Z13';linked=True
    return a.render(font,code,actor,t,link=linked,title='Новый сеанс' if code=='in' else None)
def encode(frames,fixed_palette=False):
    if fixed_palette:
        # Keep stationary metal surfaces identical even after GIF encoding.
        swatches=Image.new('RGB',(frames[0].width,frames[0].height*5))
        for i,j in enumerate((0,5,9,13,26)):
            swatches.paste(frames[j],(0,i*frames[0].height))
        palette=swatches.quantize(256)
        frames=[im.quantize(palette=palette,dither=Image.Dither.NONE) for im in frames]
    f=io.BytesIO()
    frames[0].save(f,'GIF',save_all=True,append_images=frames[1:],duration=50,loop=0,disposal=1,optimize=True)
    return f.getvalue()
def save(name,fn,n=48):
    stack=[fn(i/20) for i in range(n)]
    stack[29].save(out/(name+'.png'))
    (out/(name+'.gif')).write_bytes(encode(stack,name=='RJ45'))
def sheet(name,codes,n=48):
    save(name,lambda t:tiles([sample(c,t) for c in codes]),n)
sheet('RJ45',['blocked','restored'],64)
sheet('Pair',['pair','pair_phone'])
sheet('Individual',['hid','hid_config','shot','view'])
sheet('Files',['archive','rename','delete','purge','preview','folder'])
sheet('Power',['start','shutdown','reset','force','on','off'])
sheet('Commands',['terminal','command','prepare','result','run','script'])
sheet('Events',['in','open','mouse','keys','shot','down'])
sheet('More',['power','screen','terminal','command','up','deny'])
entry=[card_frame(ui,'Алексей',True)[0],kb('num'),kb('en'),kb('ru'),kb('sym'),kb('ext')]
tiles(entry).save(out/'Keyboard.png')
def sequence(codes):
    fade=a.Dissolve()
    current=None
    def demo(t):
        nonlocal current
        slot=min(len(codes)-1,max(0,int((t-.8)/2.65)+1 if t>=.8 else 0))
        code=codes[slot]
        image=sample(code,t-.8-(slot-1)*2.65) if code else clockface.frame(29950058,1,1)
        changed=(current is not None) if current!=slot else None
        current=slot
        return fade.frame(image,t,changed)
    return demo
save('Clock',sequence([None,'keys',None]),90)
save('Flow',sequence([None,'mouse','keys','shot',None]),199)
groups=[
('Управление','in out device mouse click keys release hid hid_config shot view view_end screen monitor stream'),
('Вход и безопасность','unlock open denied login_fail guest request registration rights allow revoke block erase password invite security deny expired'),
('ПК и питание','power usb lost start on shutdown off reset force wol connect disconnect'),
('Windows и терминал','terminal command prepare result run windows script'),
('Хранилище и доступ','storage file preview up down upload download stop folder entry rename delete purge cancel link share unlink archive restore'),
('Диски и образы','s3 busy pair approved trust forget claim access close disk approve rejected s3_deny s3_off read full media image verify eject'),
('Устройство и связь','info wait done error network settings update reboot offline online failure blocked fault restored')]
def uri(data,ext):
    return 'data:image/'+ext+';base64,'+base64.b64encode(data).decode()
def static(im):
    stream=io.BytesIO();im.save(stream,'PNG')
    return uri(stream.getvalue(),'png')
cards={}
for n,(heading,codes) in enumerate(groups,1):
    for code in codes.split():
        assert code not in cards, code
        cards[code]=sample(code,1.43)
    tiles([cards[k] for k in codes.split()],3).save(out/('group-%02d.png'%n))
assert cards.keys()==a.LABELS.keys(),cards.keys() ^ a.LABELS.keys()
scope=ast.parse((root.parents[1]/'server/mcp_extra.py').read_text(encoding='utf8'))
mapping=next(ast.literal_eval(x.value) for x in scope.body if isinstance(x,ast.Assign) and getattr(x.targets[0],'id',None)=='LCD_ACTIONS')
assert len(mapping)==48
styles="""body{color:#f5f5f7;background:#0e0e10;font:16px/1.45 system-ui;margin:0 auto;padding:24px;max-width:1080px}
header,details,section{margin-bottom:36px}h1{font-size:30px;letter-spacing:-.7px}h2{font-size:20px;margin-top:30px} p,small{color:#b6b6bf}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,314px),1fr));gap:16px}
img{display:block;width:100%;height:auto;margin:auto;border-radius:16px}summary{cursor:pointer}td{padding:7px 10px;border-bottom:1px solid #303036;overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;table-layout:fixed}td:first-child{font-family:monospace;font-size:13px}a{color:#fafafa}nav{display:flex;flex-wrap:wrap;gap:12px}
a{padding:7px 14px;border:1px solid #414145;border-radius:40px;text-decoration:none;font-size:14px}a:hover{background:#29292f}"""
def pic(data,alt):return '<img loading="lazy" alt="'+html.escape(alt)+'" src="'+data+'">'
def clip(code):
    # Local, self-contained gallery. Skipping identical adjacent frames keeps
    # the file small while preserving the original timing.
    animation=encode([sample(code,i/20) for i in range(40)],code in ('blocked','restored','fault'))
    return '<img width="320" height="172" loading="lazy" alt="'+html.escape(a.LABELS[code])+'" src="'+uri(animation,'gif')+'">'
def section(id,title,images):return '<section id="'+id+'"><h2>'+title+'</h2><div class="grid">'+''.join(images)+'</div></section>'
parts=['<!DOCTYPE html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>NanoKVM Pro · Экран</title><style>'+styles+'</style><body>',
       '<header><small>TID &nbsp; / &nbsp; NANO KVM PRO &nbsp; / &nbsp; 320 × 172</small><h1>Экран устройства</h1><p>104 анимации из кода панели. Все имена и операции вымышлены. Эта страница не соединяется с KVM. Аварийный режим показан для оценки дизайна.</p>',
       '<nav><a href="#usr">USR</a><a href="#input">Клавиатура</a><a href="#events">События</a><a href="#mcp">48 команд MCP</a></nav></header>',
       section('usr','Блокировка и восстановление удалённого доступа',[pic(uri((out/'RJ45.gif').read_bytes(),'gif'),'Кабель Ethernet')]),
       section('devices','Запрос подключения',[pic(uri((out/'Pair.gif').read_bytes(),'gif'),'Ноутбук и телефон')]),
       section('pairs','Ввод и просмотр экрана',[pic(uri((out/'Individual.gif').read_bytes(),'gif'),'Сброс USB, настройки ввода, снимок и просмотр')]),
       section('sequence','Серия действий',[pic(uri((out/'Flow.gif').read_bytes(),'gif'),'Мышь, клавиатура и снимок')]),
       section('flow','Возврат к часам',[pic(uri((out/'Clock.gif').read_bytes(),'gif'),'Ввод с клавиатуры')]),
       section('motion','Действия на экране',[pic(uri((out/(x+'.gif')).read_bytes(),'gif'),'Примеры анимаций') for x in ('Events','More')]),
       section('input','Карточка входа и клавиатура',[pic(static(im),'Локальный ввод') for im in entry]),
       section('access','Подтверждение на устройстве',[
           pic(static(touch_ui.request_frame(ui,'Подключение','Ноутбук Z13','123456',46,'Далее','laptop')),'Сверка кода'),
           pic(static(touch_ui.slide_frame(ui,'Подключение','Ноутбук Z13',0,True,31,'Разрешить','laptop')),'Свайп')]),
       '<div id="events"></div>']
for n,(heading,codes) in enumerate(groups,1):
    parts.append(section(str(n),heading,[clip(k) for k in codes.split()]))
parts.extend(['<h2 id="mcp">Как отображаются команды MCP</h2><p>Команды со схожим действием объединены. Служебные проверки не заслоняют часы. Ошибки и кадры, если они есть в ответе, могут вызвать отдельное уведомление.</p><table>'])
for k,v in sorted(mapping.items()):
    label={'silent':'Тихая проверка состояния','verify_unlock':'Подтверждённый результат входа'}.get(v,a.LABELS.get(v))
    parts.append('<tr><td>'+html.escape(k)+'</td><td>'+html.escape(label)+'</td></tr>')
parts.append('</table><p><a href="#">Наверх</a></p></body></html>')
(out/'NanoKVM.html').write_text('\n'.join(parts),encoding='utf8')
print('gallery',len(cards),'tools',len(mapping))

