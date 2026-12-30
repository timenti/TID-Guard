"""Read eligible TID Guard releases. No authorization header, proxy settings or site data."""
import json,re,time,urllib.request,urllib.parse
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from release_public import PUBLIC
import release_shared as package
from release_shared import require,version,is_beta

REPO='timenti/TID-Guard'
WEB='https://github.com/'+REPO+'/releases/'
API='https://api.github.com/repos/'+REPO+'/releases/latest'
ASSET='TID-Update.zip'
HOSTS={'api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'}
def allowed(url):
    p=urllib.parse.urlsplit(url)
    require(p.scheme=='https' and p.netloc in HOSTS and not p.fragment,'release origin')
class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        allowed(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def read(url,limit,guard):
    allowed(url)
    guard()
    req=urllib.request.Request(url,headers={'User-Agent':'TID-Guard-Updates/1','Accept-Encoding':'identity'})
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),Redirect())
    until=time.monotonic()+70
    with client.open(req,timeout=12) as res:
        allowed(res.geturl())
        require(res.status==200 and int(res.headers.get('Content-Length',0))<=limit,'size or status')
        data=bytearray()
        while True:
            guard()
            require(time.monotonic()<until,'deadline')
            block=res.read(min(65536,limit+1-len(data)))
            if not block:break
            data.extend(block)
            require(len(data)<=limit,'asset too large')
        require(data and int(res.headers.get('Content-Length',len(data)))==len(data),'truncated asset')
        return bytes(data)
def _eligible(entry,beta):
    tag=entry['tag_name']
    preview=is_beta(tag)
    require(entry.get('draft') is False and entry.get('prerelease') is preview
            and (beta or not preview) and entry.get('html_url')==WEB+'tag/'+tag,'release metadata')
    for name in (ASSET,ASSET+'.sig'):
        asset,=[a for a in entry['assets'] if a['name']==name]
        require(asset['browser_download_url']==WEB+'download/'+tag+'/'+name and asset['state']=='uploaded','missing release asset')
    return tag

def stable_tag(guard,fetch=read):
    return _eligible(json.loads(fetch(API,262144,guard)),False)

def latest(current,guard,fetch=read,*,beta=False):
    best=stable_tag(guard,fetch)
    if beta:
        # Keep the stable endpoint independent. Never trust publication order.
        for page in range(1,6):
            url=API.rsplit('/',1)[0]+'?per_page=20&page='+str(page)
            batch=json.loads(fetch(url,1048576,guard))
            require(isinstance(batch,list) and len(batch)<=20,'release list')
            for entry in batch:
                if not isinstance(entry,dict) or entry.get('prerelease') is not True:continue
                try:tag=_eligible(entry,True)
                except (KeyError,TypeError,ValueError):continue
                if version(tag)>version(best):best=tag
            if len(batch)<20:break
    return best if version(best)>version(current) else None

def download(current,tag,guard,fetch=read,*,beta=False):
    require(version(tag)>version(current) and (beta or not is_beta(tag)),'version or channel')
    return signed_asset(tag,guard,fetch)

def signed_asset(tag,guard,fetch=read):
    version(tag)
    url=WEB+'download/'+tag+'/'+ASSET
    signature=fetch(url+'.sig',64,guard)
    require(len(signature)==64,'signature size')
    raw=fetch(url,4*1024*1024,guard)
    # Verify the exact bytes before opening the ZIP. The selected tag is also inside it.
    Ed25519PublicKey.from_public_bytes(PUBLIC).verify(signature,package.KEY+raw)
    return raw,signature
