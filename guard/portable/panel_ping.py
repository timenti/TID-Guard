"""One cancellable, local-socket-only ping operation. No caller-supplied addresses."""
import asyncio,contextlib,json,os,signal,time
from pathlib import Path
import net_scope

def valid(ms):
    return ms is None or type(ms) is int and 1<=ms<=3500

async def launch():
    import pwd
    who=pwd.getpwnam('tid-portable-run')
    if who.pw_uid<100 or who.pw_uid==65534 or who.pw_gid==0:raise ValueError()
    script=Path(__file__).with_name('broker.py').resolve()
    return await asyncio.create_subprocess_exec('/usr/bin/python3','-IB',str(script),'worker',
        user=who.pw_uid,group=who.pw_gid,extra_groups=(),cwd='/',start_new_session=True,
        env={'PATH':'/usr/bin:/bin'},stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,limit=256)

async def cancel(proc):
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):os.killpg(proc.pid,signal.SIGKILL)
    await proc.wait()

async def qualify(nodes,batch,allowed):
    """Bounded preflight in the existing unprivileged ping worker."""
    from route_rank import WIDTH
    if not 1<=len(batch)<=WIDTH or not await asyncio.to_thread(allowed):return {}
    proc=await launch()
    try:
        if not await asyncio.to_thread(allowed):return {}
        payload=json.dumps(dict(job='qualify',value=[nodes[i] for i in batch])).encode()
        out,_=await asyncio.wait_for(proc.communicate(input=payload),12)
        if proc.returncode or len(out)>WIDTH*64 or not await asyncio.to_thread(allowed):return {}
        scores={}
        for line in out.splitlines():
            idx,v=json.loads(line)
            if type(idx) is not int or not 0<=idx<len(batch) or batch[idx] in scores:return {}
            if type(v) is dict:
                if set(v)!={'ms','http'} or not valid(v['ms']) or v['ms'] is None or type(v['http']) is not int:return {}
                v='origin-down' if v['http'] in (502,530) else None
            elif not valid(v):return {}
            scores[batch[idx]]=v
        return scores if len(scores)==len(batch) else {}
    finally:await cancel(proc)

async def execute(m,msg,reader,writer,network,boundary):
    async def write(obj):
        writer.write(json.dumps(obj,separators=(',',':')).encode()+b'\n')
        await asyncio.wait_for(writer.drain(),.75)
    if set(msg)!={'action','revision'} or msg['action']!='ping':return {'error':'invalid'}
    d=m.candidate()
    if msg['revision']!=d['revision']:return {'error':'stale'}
    if not d['nodes']:return {'error':'empty'}
    if getattr(m,'ping_busy',False):return {'error':'busy'}
    m.ping_busy=True
    try:
        if not m.permit():return {'error':'locked'}
        net=await asyncio.to_thread(network)
        policy=net_scope.read()
        if not net or net_scope.effective(d['mode'],net[2],policy)=='off':return {'error':'scope'}
        def allowed():
            return (m.permit() and not reader.at_eof() and not writer.is_closing() and
                    m.candidate()['revision']==d['revision'] and net_scope.read()==policy and net[1]==boundary())
        if not allowed():return {'error':'stale'}
        proc=await launch()
        queue=None
        try:
            if not allowed():return {'error':'stale'}
            # An explicit full-list measurement still covers every server.
            # Queue previously proven exits first, keeping the catalogue intact.
            order=list(range(len(d['nodes'])))
            history=getattr(m,'history',None)
            if history is not None:
                preferred,others=history.groups(net[2],d['servers'],set())
                order=preferred+others
            proc.stdin.write(json.dumps(dict(job='ping',order=order,value=[d['nodes'][i] for i in order])).encode())
            await asyncio.wait_for(proc.stdin.drain(),1.5)
            proc.stdin.close()
            remaining=set(range(-1,len(d['nodes'])))
            replies=[]
            auto_ok=False
            end=time.monotonic()+min(78,16+4*((len(remaining)+3)//4))
            while remaining:
                if not allowed():return {'error':'stale'}
                if time.monotonic()>=end:return {'error':'timeout'}
                if queue is None:queue=asyncio.create_task(proc.stdout.readline())
                if not (await asyncio.wait({queue},timeout=.12))[0]:continue
                raw=queue.result()
                queue=None
                if not raw or len(raw)>48:return {'error':'server'}
                i,ms=json.loads(raw)
                status={}
                if type(ms) is dict:
                    if (set(ms)!={'ms','http'} or type(ms['http']) is not int
                        or not 400<=ms['http']<=599 or ms['ms'] is None):return {'error':'server'}
                    status['http']=ms['http']
                    ms=ms['ms']
                if type(i) is not int or i not in remaining or not valid(ms):return {'error':'server'}
                if not allowed():return {'error':'stale'}
                remaining.remove(i)
                if i!=-1:i=order[i]
                if i==-1:auto_ok=ms is not None and not status
                elif ms is not None and not status:replies.append((ms,i))
                await write(dict(id='auto' if i==-1 else d['servers'][i]['id'],ms=ms,**status))
            if await asyncio.wait_for(proc.wait(),3)!=0:return {'error':'server'}
            if net!=await asyncio.to_thread(network) or not allowed():return {'error':'stale'}
            # Ephemeral startup order only. Never alter saved or manual selection.
            m.auto_seed=(net,d['revision'],time.monotonic(),min(replies)[1]) if replies and auto_ok else None
            return {'done':True}
        finally:
            if queue is not None:
                queue.cancel()
                await asyncio.gather(queue,return_exceptions=True)
            await cancel(proc)
    finally:m.ping_busy=False

