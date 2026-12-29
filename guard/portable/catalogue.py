"""Local LCD metadata. A display title is never an ID, routing instruction or Guard response."""
import re,secrets,json,base64,unicodedata
from urllib.parse import unquote
TYPES={'vless':'VLESS','vmess':'VMess','trojan':'Trojan','hysteria2':'Hysteria 2','shadowsocks':'Shadowsocks','socks':'SOCKS5'}
# Fallback for missing or unsafe titles. These are provider hints, not GeoIP.
COUNTRIES={
 'nl':('Нидерланды','netherlands','amsterdam','амстердам','holland'),
 'de':('Германия','germany','frankfurt','франкфурт','berlin','берлин'),
 'fi':('Финляндия','finland','helsinki','хельсинки'),
 'fr':('Франция','france','paris','париж'),
 'gb':('Великобритания','united kingdom','uk','london','лондон'),
 'us':('США','usa','united states','new york','нью-йорк'),
 'tr':('Турция','turkey','türkiye','istanbul','стамбул'),
 'se':('Швеция','sweden','stockholm','стокгольм'),
 'pl':('Польша','poland','warsaw','варшава'),
 'ch':('Швейцария','switzerland','zurich','цюрих'),
 'at':('Австрия','austria','vienna','вена'),
 'ca':('Канада','canada','toronto','торонто'),
 'lv':('Латвия','latvia','riga','рига'),
 'ee':('Эстония','estonia','tallinn','таллин'),
 'lt':('Литва','lithuania','vilnius','вильнюс'),
 'cz':('Чехия','czechia','prague','прага'),
 'es':('Испания','spain','madrid','мадрид'),
 'it':('Италия','italy','milan','милан'),
 'jp':('Япония','japan','tokyo','токио'),
 'sg':('Сингапур','singapore'),
 'au':('Австралия','australia','sydney'),
 'ru':('Россия','russia','moscow','москва'),
 'kz':('Казахстан','kazakhstan','almaty'),
 'ae':('ОАЭ','uae','dubai','дубай'),
 'am':('Армения','armenia','yerevan'),
 'ge':('Грузия','georgia','tbilisi'),
 'il':('Израиль','israel','tel aviv'),
 'ro':('Румыния','romania','bucharest'),
 'no':('Норвегия','norway','oslo'),
 'dk':('Дания','denmark','copenhagen'),
 'be':('Бельгия','belgium','brussels'),
 'bg':('Болгария','bulgaria','sofia'),
 'pt':('Португалия','portugal','lisbon'),
 'hu':('Венгрия','hungary','budapest'),
 'rs':('Сербия','serbia','belgrade'),
 'ie':('Ирландия','ireland','dublin'),
 'in':('Индия','india','mumbai'),
 'hk':('Гонконг','hong kong'),
 'br':('Бразилия','brazil'),
}
def raw_title(row):
    if isinstance(row,str):
        if '#' in row:return unquote(row.split('#',1)[1][:1024],errors='strict')
        if row.lower().startswith('vmess://'):
            return json.loads(base64.urlsafe_b64decode(row[8:]+'===' )).get('ps','')
        return ''
    return row.get('remarks') or row.get('ps') or row.get('remark') or row.get('name') or row.get('tag') or ''

def safe_title(value):
    if type(value) is not str or len(value)>128:return ''
    if any(unicodedata.category(c).startswith('C') or c in '\u2028\u2029\ufffd' for c in value):return ''
    value=' '.join(unicodedata.normalize('NFC',value).split())
    if not value or len(value)>64:return ''
    check=unicodedata.normalize('NFKC',value).casefold()
    if (re.search(r'[@<>{}\\/:=%?&]|(?:\w[\-.]*)\.\w|[0-9]{7}|[a-f0-9]{12}|[a-z0-9_-]{22}',check)
        or re.search(r'(?:secret|token|password|passwd|username|uuid|api.?key|private.?key|пароль|ключ|подписк)',check)
        or check in ('автовыбор','авто','auto','нет ответа','нужен выбор','нет подписки','нет данных')):return ''
    if not any(c.isalnum() for c in value):return ''
    if re.sub(r'[^a-zа-яё0-9]','',check) in ('автовыбор','авто','auto','нетответа','нуженвыбор','нетподписки','нетданных'):return ''
    return value

def title(row,node):
    try:
        value=safe_title(raw_title(row))
        # A provider may copy a credential or host into its remark.
        def private(o):
            if not isinstance(o,dict):return False
            for key,part in o.items():
                if key in ('username','password','uuid','server','server_name','public_key','short_id','auth_str') and isinstance(part,str) and part:
                    if part.casefold() in value.casefold():return True
                if private(part):return True
            return False
        return '' if private(node) else value
    except (ValueError,TypeError,AttributeError,RecursionError):return ''

def location(row):
    try:
        title=raw_title(row)
        if not isinstance(title,str):return ''
        text=title[:128].casefold()
        for code in COUNTRIES:
            if ''.join(chr(0x1f1e6+ord(c)-97) for c in code) in text:return code
        words=' '+re.sub(r'[^a-zа-яёü-]+',' ',text.replace('-',' ')).strip()+' '
        for code,terms in COUNTRIES.items():
            if any(' '+word.casefold().replace('-',' ')+' ' in words for word in (code,*terms)):return code
    except (ValueError,TypeError,AttributeError,RecursionError):pass
    return ''
def profile(old,nodes,codes,same,titles=None):
    # Random IDs are never derived from subscription secrets. Match complete normalized profiles.
    previous=old.get('servers',[]) if same else []
    rows=[]
    if titles is None:titles=['']*len(nodes)
    for node,code,name in zip(nodes,codes,titles,strict=True):
        prior=next((meta for prev,meta in zip(old['nodes'],previous) if prev==node),None)
        meta=dict(id=prior['id'] if prior else secrets.token_hex(12),country=code)
        if name:meta['title']=name
        rows.append(meta)
    return dict(servers=rows,selection=old.get('selection','auto') if same else 'auto')
def selected(d):
    pick=d.get('selection','auto')
    if pick=='auto':return d['nodes']
    return [node for node,meta in zip(d['nodes'],d.get('servers',())) if meta['id']==pick]
def view(d):
    rows=[]
    for node,meta in zip(d['nodes'],d.get('servers',())):
        item=dict(id=meta['id'],country=meta['country'],kind=node['type'])
        name=safe_title(meta.get('title'))
        if name:item['title']=name
        rows.append(item)
    return dict(revision=d['revision'],servers=rows,selection=d.get('selection','auto'),mode=d['mode'],updated=d['updated'])
def friendly(rows):
    names=[]
    for row in rows:
        name=safe_title(row.get('title'))
        if name:
            similar=[r['id'] for r in rows if r.get('title')==name]
            if len(similar)>1:name+=' · '+str(sorted(similar).index(row['id'])+1)
            names.append(name)
            continue
        code=row['country']
        base=COUNTRIES[code][0] if code else 'Сервер'
        similar=[r for r in rows if r['country']==code and not r.get('title')]
        if len(similar)>1 or not code:
            rank=sorted(r['id'] for r in similar).index(row['id'])+1
            base+=' '+str(rank)
        names.append(base)
    return names

def physical(manager,msg):
    """Narrow local API. No URLs, no credentials, no change to the master/network permissions."""
    if not manager.permit():return {'error':'locked'}
    if msg==dict(action='list'):return view(manager.candidate())
    if not isinstance(msg,dict) or not all(type(v) is str for v in msg.values()):return {'error':'invalid'}
    kind=msg.get('action')
    if kind not in ('select','strategy','refresh'):return {'error':'invalid'}
    if set(msg)!=({'action','revision'} if kind=='refresh' else {'action','revision','value'}):
        return {'error':'invalid'}
    d=manager.candidate()
    if msg['revision']!=d['revision']:return {'error':'stale'}
    if not d['nodes'] or not d['url']:return {'error':'empty'}
    if kind=='refresh':
        result=manager.reload(d)
        if 'error' in result:return {'error':result['error']}
        if not manager.permit():return {'error':'locked'}
        return view(manager.candidate())
    if not manager.lock.acquire(False):return {'error':'busy'}
    try:
        if manager.candidate() is not d:return {'error':'stale'}
        value=msg['value']
        if kind=='strategy':
            if d['mode']=='off':return {'error':'disabled'}
            if value not in ('auto','always'):return {'error':'invalid'}
            new=dict(d,mode=value)
        else:
            if not (value=='auto' or any(n['id']==value for n in d.get('servers',()))):return {'error':'stale'}
            new=dict(d,selection=value)
        if not manager.permit():return {'error':'locked'}
        if new!=d:
            new['revision']=secrets.token_hex(16)
            manager.vault.save(new)
            manager.data=new
        return view(manager.candidate())
    finally:manager.lock.release()

