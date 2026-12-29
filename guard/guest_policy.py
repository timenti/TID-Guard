"""Local Guest controls. Persistent permissions attach only to a guest and one revision."""
import json,asyncio,time
STANDARD=('monitors','video','volume','keyboard','mouse','fullscreen','collapse')
OPTIONAL=('microphone','power','wol','image','storage','storage_download','storage_upload','storage_delete','storage_transfers','storage_links','storage_devices')
TOOLS=STANDARD+OPTIONAL

def selected(values):
    """Canonical allowlist. An empty selection is an intentional view-only grant."""
    if (type(values)!=list or len(values)>len(TOOLS)
            or any(type(t)!=str or t not in TOOLS for t in values)
            or len(set(values))!=len(values)):
        raise ValueError('Invalid guest permissions')
    if any(t.startswith('storage_') for t in values) and 'storage' not in values:
        raise ValueError('Storage required')
    if 'storage_links' in values and 'storage_download' not in values:
        raise ValueError('Download required for sharing')
    return tuple(t for t in TOOLS if t in values)

def scope(uid,revision,name):
    import hashlib
    return hashlib.sha256(json.dumps([uid,revision,name]).encode()).hexdigest()[:40]

def channel_scope(ch):
    u=ch.principal
    name=ch.display_id if u.user_id<0 else getattr(u,'email',None) or getattr(u,'username','')
    return scope(u.user_id,getattr(u,'revision',0),name)

def file_ceiling(ch):
    rights=[]
    if enabled(ch,'storage_download'):rights.append('download')
    if enabled(ch,'storage_upload'):rights.extend(('upload','mkdir'))
    if enabled(ch,'storage_delete'):
        rights.append('delete')
        if 'upload' in rights:rights.append('overwrite')
    return rights

def listed(db,name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())
def tools_for(db,key,revision):
    if listed(db,'tid_guest_tools'):
        row=db.execute('SELECT tools,revision FROM tid_guest_tools WHERE uid=?',(key,)).fetchone()
        if row:
            if row[1]!=revision:return ()
            try:items=json.loads(row[0])
            except (TypeError,ValueError):return ()
            if type(items)!=list or any(type(t)!=str or t not in TOOLS for t in items):return ()
            return tuple(t for t in TOOLS if t in items)
    return STANDARD
def tools(store,p):
    if p.role!='guest':return ()
    if p.user_id==-1:return STANDARD
    with store._db() as db:
        if not db.execute("SELECT 1 FROM users WHERE role='guest' AND enabled=1 AND id=? AND revision=?",(p.user_id,p.revision)).fetchone():
            raise ValueError('Inactive account')
        return tools_for(db,p.user_id,p.revision)
def accounts(store):
    with store._db() as db:
        db.execute('BEGIN')
        auto=set()
        if listed(db,'lcd_guest_auto'):
            auto=set(map(tuple,db.execute('SELECT user_id,revision FROM lcd_guest_auto')))
        return [dict(id=k,version=v,enabled=bool(en),name=name,auto=bool(en and (k,v) in auto),
                     tools=list(tools_for(db,k,v)))
                for k,v,en,name in db.execute("SELECT id,revision,enabled,COALESCE(email,username) FROM users WHERE role='guest' ORDER BY enabled DESC,id")]

def change(store,p,previous):
    op=p.get('op')
    if op not in ('block','restore','erase','tools') or type(p.get('id'))!=int or type(p.get('version'))!=int:return False
    expected={'op','id','version'}
    if op=='tools':
        expected.add('tools')
        if 'auto' in p:
            if type(p['auto'])!=bool:return False
            expected.add('auto')
    if set(p)!=expected:return False
    k,v=p['id'],p['version']
    if not previous or previous['id']!=k or previous['version']!=v or k<1:return False
    if op=='tools':
        try:values=selected(p['tools'])
        except ValueError:return False
    with store._db() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT subject,email,username,enabled FROM users WHERE id=? AND revision=? AND role='guest'",(k,v)).fetchone()
        if not row:return False
        subject,email,name,en=row
        if previous['name']!=(email or name) or bool(en)!=previous['enabled']:return False
        if op=='restore' and en or op in ('block','tools') and not en:return False
        current=tools_for(db,k,v)
        if tuple(previous['tools'])!=current:return False
        if op=='tools':
            if values==current and p.get('auto',previous['auto'])==previous['auto']:return False
        else:values=current
        auto=False
        if listed(db,'lcd_guest_auto'):
            auto=bool(db.execute('SELECT 1 FROM lcd_guest_auto WHERE user_id=? AND revision=?',(k,v)).fetchone())
            if auto!=previous['auto']:return False
            db.execute('DELETE FROM lcd_guest_auto WHERE user_id=?',(k,))
        db.execute('CREATE TABLE IF NOT EXISTS tid_guest_tools(uid INTEGER PRIMARY KEY,revision INTEGER NOT NULL,tools TEXT NOT NULL)')
        db.execute('DELETE FROM tid_guest_tools WHERE uid=?',(k,))
        if op=='erase':
            db.execute('DELETE FROM invitations WHERE subject=? OR email=?',(subject,email))
            db.execute('DELETE FROM mail_challenges WHERE email=?',(email,))
            db.execute("DELETE FROM users WHERE role='guest' AND id=? AND revision=?",(k,v))
        else:
            db.execute("UPDATE users SET enabled=?,revision=revision+1 WHERE id=? AND role='guest'",(int(op!='block'),k))
            db.execute('INSERT INTO tid_guest_tools VALUES(?,?,?)',(k,v+1,json.dumps(values)))
            if op=='tools' and p.get('auto',auto):
                db.execute('CREATE TABLE IF NOT EXISTS lcd_guest_auto(user_id INTEGER PRIMARY KEY,revision INTEGER NOT NULL)')
                db.execute('INSERT INTO lcd_guest_auto VALUES(?,?)',(k,v+1))
            if op=='block':
                db.execute('UPDATE invitations SET revoked=? WHERE subject=? OR email=?',(int(time.time()),subject,email))
                db.execute('UPDATE mail_challenges SET cancelled=? WHERE email=?',(int(time.time()),email))
        db.commit()
        return True

async def manage(vis,p):
    k,v=p.get('id'),p.get('version')
    if type(k)!=int or type(v)!=int:return False
    g=vis.gateway
    row=getattr(vis,'account_views',{}).get((k,v))
    vis.account_views={}
    vis.listed={}
    if not row or vis.ready or g.physical._active() is not None:return False
    async with g.control_lock:
        if not await asyncio.to_thread(change,g.auth,p,row):return False
        if hasattr(g,'sync_guests'):await g.sync_guests()
        for ch in tuple(g.channels):
            u=ch.principal or getattr(ch,'waiting_guest',None)
            if u and u.role=='guest' and u.user_id==k:await ch.close('revoked')
        from guard_history import record
        record(g,{'erase':'Аккаунт удалён','block':'Гость заблокирован','restore':'Гость разблокирован','tools':'Права изменены'}[p['op']],note=row['name'])
        return True

def enabled(ch,feature):
    return ch.principal.role=='owner' or feature in getattr(ch,'tid_tools',())
def hid_allowed(ch,report):
    if ch.principal.role=='owner':return True
    if report==b'\x00':return True
    if not report:return False
    return (report[0]==1 and enabled(ch,'keyboard')) or (report[0]==2 and enabled(ch,'mouse'))
def native(ch,method,path,base):
    if ch.principal.role=='owner':return True
    route=(method,path)
    extra={'power':{('GET','/api/vm/gpio'),('POST','/api/vm/gpio')},
           'wol':{('GET','/api/network/wol/mac'),('POST','/api/network/wol')},
           'image':{('GET','/api/storage/image'),('GET','/api/storage/image/mounted'),('POST','/api/storage/image/mount')}}
    for feature,routes in extra.items():
        if route in routes:return enabled(ch,feature)
    if route not in base:return False
    if path.startswith('/api/stream/'):return enabled(ch,'video')
    if path=='/api/hid/reset':return enabled(ch,'keyboard') and enabled(ch,'mouse')
    if path=='/api/hid/mode' and method=='POST':return enabled(ch,'mouse')
    if path.startswith('/api/hid/') and path!='/api/hid/mode':return enabled(ch,'keyboard')
    return True
