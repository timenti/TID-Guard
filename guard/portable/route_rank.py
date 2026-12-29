"""Network-scoped, bounded hints. A hint is never evidence for a new connection."""
import json
import re
import stat
import os
from portable import durable

WIDTH=3
MAX_NETWORKS=32
MAX_GOOD=12
RETRY=45
SAMPLE_TTL=15

def valid(value,size):
    return type(value) is str and len(value)==size and re.fullmatch('[a-f0-9]+',value) is not None

def mask(channels):
    return sum(1<<n for n in channels)

class History:
    """Only anonymous network keys, opaque catalogue IDs and proven route masks."""
    def __init__(self,path=None):
        self.path=path
        self.rows={}
        if path is None:return
        try:
            s=path.lstat()
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_size>32768:return
            if os.name=='posix' and (s.st_uid!=os.geteuid() or s.st_mode&0o077):return
            data=json.loads(path.read_bytes())
            if type(data) is not dict or len(data)>MAX_NETWORKS:return
            for key,rows in data.items():
                if not valid(key,64) or type(rows) is not list or len(rows)>MAX_GOOD:return
                if any(type(r) is not list or len(r)!=2 or not valid(r[0],24) or
                       type(r[1]) is not int or r[1] not in (1,2,3) for r in rows):return
                if len({r[0] for r in rows})!=len(rows):return
            self.rows=data
        except (OSError,ValueError,RecursionError):pass

    def record(self,key,ident,channels,permit):
        if not valid(key,64) or not valid(ident,24) or not channels or not permit():return
        old=self.rows.get(key,[])
        bits=mask(channels)
        if bits not in (1,2,3):return
        # A partial route cannot certify the other channel. Keep an existing
        # paired result, but never combine successes from two different trials.
        if [ident,3] in old:bits=3
        latest=([[ident,bits]]+[r for r in old if r[0]!=ident])[:MAX_GOOD]
        if old==latest:return
        data=dict(self.rows)
        data.pop(key,None)
        data[key]=latest
        if len(data)>MAX_NETWORKS:del data[next(iter(data))]
        if not permit():return
        if self.path is not None:
            try:durable(self.path,json.dumps(data,separators=(',',':')).encode('ascii'))
            except OSError:return  # A full disk must not tear down the tunnel.
        self.rows=data

    def recent(self,key,servers,channels,wall,uptime,epoch):
        """One restart hint, only for this network's latest actual proof."""
        if not epoch or not self.path or not self.rows or next(reversed(self.rows))!=key:return None
        if not self.rows[key]:return None
        try:age=wall-self.path.lstat().st_mtime
        except OSError:return None
        if not (0<=age<min(1800,uptime-epoch/1e6)):return None
        ident,bits=self.rows[key][0]
        if not channels or bits&mask(channels)!=mask(channels):return None
        return next((i for i,s in enumerate(servers) if s['id']==ident),None)

    def groups(self,key,servers,channels,seed=None):
        bits=mask(channels)
        idx={s['id']:i for i,s in enumerate(servers)}
        known=[idx[k] for k,b in self.rows.get(key,[]) if k in idx and b&bits==bits]
        other=[i for i in range(len(servers)) if i not in known]
        for part in (known,other):
            if seed in part:part.insert(0,part.pop(part.index(seed)))
        return known,other

class Round:
    """One bounded pass. Test known servers before scheduling any other one."""
    def __init__(self,key,groups,*,resume=None):
        self.key=key
        self.groups=[list(g) for g in groups]
        self.resume=resume if resume in self.groups[0] else None
        self.pending=None
        self.queue=[]
        self.queued_at=None
        self.current=None
        self.trial=None
        self.next_try=0
        self.samples=0
        self.cut=None
        self.first=None
        self.confirmed=False
        self.verify=None
        self.check_at=0
        self.bad=0
        self.failures=[]
        self.weak=[]
        self.recheck=None
        self.recovered=set()

    def cancel(self):
        if self.pending is not None:self.pending.cancel()
        if self.verify is not None:self.verify.cancel()
        self.verify=None
        self.pending=None
    def reject(self):
        self.recheck=None
        if self.verify is not None:self.verify.cancel()
        self.verify=None
        self.check_at=0
        self.current=self.trial=self.first=self.cut=None
        self.confirmed=False
        self.samples=self.bad=0
        self.failures.clear()
    def retain(self,now):
        """A last-moment recovery only earns a new trial, never a success."""
        old=self.recheck
        if old is None or old in self.recovered or self.current is None:return False
        self.queue.insert(0,self.current)
        self.recovered.add(old)
        self.reject()
        self.current=old
        self.trial=now
        return True
    def observe(self,now,live,channels,submit,failed_at=0):
        if self.trial is None:return 'new'
        if all(v is True for v in live):
            self.bad=0
            self.failures.clear()
            if self.confirmed:return 'stable'
            if self.first is None:self.first=now
            self.samples+=1
            # Recheck the public origin after both clients are healthy.
            # A 502/530 bootstrap can never confer good history by itself.
            if self.verify is None and now>=self.check_at:
                self.verify=submit([self.current])
            if self.samples>=2 and now-self.first>=2 and self.verify is not None and self.verify.done():
                try:score=self.verify.result().get(self.current)
                except Exception:score=None
                self.verify=None
                if type(score) is int and 1<=score<=3500:
                    self.confirmed=True
                    return 'confirmed'
                if now-self.first>=15:
                    self.reject()
                    return 'failed'
                self.check_at=now+4
            return 'checking'
        if self.verify is not None:self.verify.cancel()
        self.verify=None
        self.samples=0
        self.first=None
        if any(live[i] is False for i in channels):self.bad+=1
        else:self.bad=0
        # Do not disturb a usable half on account of the unrelated direct half.
        if all(live[i] is True for i in channels):return 'partial'
        # A cached pre-switch failure is not a failure of this server. Only
        # accelerate a narrow MCP trial when the other channel is still up.
        if live[1] is not False:self.failures.clear()
        elif failed_at and (not self.failures or failed_at>self.failures[-1]):
            self.failures=(self.failures+[failed_at])[-2:]
        fast=(channels=={1} and live[0] is True and len(self.failures)==2
              and self.failures[1]-self.failures[0]>=1 and not self.confirmed)
        grace=90 if 0 in channels and live[1] is True else 10 if fast else 24
        if (self.bad>=3 and now-self.trial>=grace) or (not self.confirmed and now-self.trial>=grace+15):
            old=self.current if channels=={1} and live==(True,False) and not self.confirmed else None
            self.reject()
            if old not in self.recovered:self.recheck=old
            return 'failed'
        return 'checking'
    def next(self,now,submit):
        if self.current is not None:return self.current
        # A selected route can run for hours. Don't switch to its old runner-up
        # without retesting it when that route later goes down.
        if self.queue and self.queued_at is not None and now-self.queued_at>=SAMPLE_TTL:
            self.groups.insert(0,self.queue)
            self.queue=[]
            self.queued_at=None
        if self.pending is not None:
            if not self.pending.done():return None
            future,self.pending=self.pending,None
            try:scores=future.result()
            except Exception:scores={}
            self.queued_at=now
            for ms,i in sorted((ms,i) for i,ms in scores.items()
                               if i in self.batch and type(ms) is int and 1<=ms<=3500):
                self.queue.append(i)
            # Never revive a failed sample or prefer a runner-up on a later retry.
            if self.resume in self.queue:
                self.queue.insert(0,self.queue.pop(self.queue.index(self.resume)))
            self.resume=None
            # A local origin outage can return 502/530 through *every* exit.
            # Such samples can only bootstrap a dead website, never win by ms.
            if 0 in self.key[-1]:
                self.weak.extend(i for i in self.batch if scores.get(i)=='origin-down')
        if not self.queue:
            part=next((group for group in self.groups if group),None)
            if part:
                self.batch=part[:WIDTH]
                del part[:WIDTH]
                self.pending=submit(self.batch)
                return None
            if self.weak:
                self.queue,self.weak=self.weak,[]
                self.queued_at=None
            else:
                if not self.next_try:self.next_try=now+RETRY
                return None
        self.current=self.queue.pop(0)
        return self.current
