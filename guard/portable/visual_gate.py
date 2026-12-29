"""Offline pixel regression gate. Never approve new screenshots during a build."""
from pathlib import Path
import hashlib,io,json,sys,zipfile
from PIL import Image,ImageChops,ImageEnhance
HERE=Path(__file__).resolve().parent
REFERENCE=HERE/'visual_reference.json'

def digest(im):
    if im.mode!='RGB' or im.size!=(320,172):
        raise ValueError('panel frame geometry')
    return hashlib.sha256(im.tobytes()).hexdigest()

def differences(saved,current):
    return {k:'added' if k not in saved else 'missing' if k not in current else 'changed'
            for k in sorted(saved.keys()|current.keys()) if saved.get(k)!=current.get(k)}

def compare(out,frames):
    saved=json.loads(REFERENCE.read_text('utf8'))
    current={key:digest(im) for key,im in frames.items()}
    changes=differences(saved,current)
    (out/'Panel-diff.json').write_text(json.dumps(changes,indent=2),'utf8')
    (out/'Panel-current.json').write_text(json.dumps(current,indent=1,sort_keys=True)+'\n','utf8')
    if not changes:
        print('Matched all',len(saved),'panel reference frames.')
        return
    archive=out/'reference-frames.zip'
    if archive.is_file():
        with zipfile.ZipFile(archive) as z:
            folder=out/'visual-changes'
            for k,change in changes.items():
                target=folder/(k+'.png')
                target.parent.mkdir(exist_ok=True,parents=True)
                blank=Image.new('RGB',(320,172))
                old=Image.open(io.BytesIO(z.read(k+'.png'))) if change!='added' else blank
                if k in saved and digest(old)!=saved[k]:continue
                new=frames.get(k,blank)
                diff=ImageChops.difference(old,new).point(lambda v:min(255,5*v))
                page=Image.new('RGB',(964,172),'#373739')
                for i,im in enumerate((old,new,diff)):page.paste(im,(i*322,0))
                page.save(target)
    raise AssertionError(('Review panel changes',len(changes),list(changes)[:6]))

def check_gate():
    im=Image.new('RGB',(320,172))
    record={'same':digest(im),'removed':digest(im),'one_pixel':digest(im)}
    im.putpixel((0,0),(0,0,1))
    assert differences(record,dict(same=record['same'],new=digest(im),one_pixel=digest(im)))=={
        'new':'added','one_pixel':'changed','removed':'missing'}
    try:digest(Image.new('RGB',(320,171)))
    except ValueError:return
    raise AssertionError('missing geometry gate')

if __name__=='__main__':
    check_gate()
    out=Path(sys.argv[1])
    index=json.loads((out/'review/index.json').read_text('utf8'))
    compare(out,{g+'/'+k:Image.open(out/'review'/g/(k+'.png')).copy() for g,items in index.items() for k in items})

