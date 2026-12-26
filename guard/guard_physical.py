"""Physical consent broker; Unix root peer only, never an HTTP approval route."""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import struct
import time
import uuid

from guard_auth import AuthError, LocalIdentity


@dataclass
class PhysicalRequest:
    id: str
    version: str
    purpose: str
    identity: LocalIdentity
    binding: str
    match_code: str
    expires_at: float
    owner: object
    result: asyncio.Future

    def public(self):
        return {'id': self.id, 'version': self.version, 'purpose': self.purpose,
                'email': self.identity.email, 'subject': self.identity.subject,
                'match_code': self.match_code, 'expires_at': self.expires_at}


class PhysicalBroker:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.server = None
        self.pending = None

    async def start(self):
        if self.path is None:
            return
        info = self.path.parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError('Private owned approval socket directory required')
        if self.path.exists() or self.path.is_symlink():
            info = self.path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
                raise ValueError('Refusing unexpected approval socket')
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.settimeout(0.2)
                probe.connect(str(self.path))
            except ConnectionRefusedError:
                self.path.unlink()
            else:
                raise ValueError('Approval broker is already running')
            finally:
                probe.close()
        self.server = await asyncio.start_unix_server(self._client, path=self.path, limit=4096)
        os.chmod(self.path, 0o600)

    async def close(self):
        self.cancel()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
            self.path.unlink(missing_ok=True)

    def _active(self):
        current = self.pending
        if current and (current.expires_at <= time.time() or getattr(current.owner, 'closing', False)):
            self.cancel(current.owner)
        return self.pending

    def request(self, owner, identity, purpose, binding, ttl=60):
        if purpose not in ('owner_enroll', 'owner_recover', 'guest_recover', 'password_reset'):
            raise AuthError('forbidden')
        if self._active() is not None:
            raise AuthError('physical_busy')
        request = PhysicalRequest(str(uuid.uuid4()), secrets.token_hex(16), purpose, identity, binding,
                                  f'{secrets.randbelow(1000000):06d}', time.time() + min(60,ttl), owner,
                                  asyncio.get_running_loop().create_future())
        self.pending = request
        return request

    def cancel(self, owner=None):
        request = self.pending
        if request and (owner is None or request.owner is owner):
            self.pending = None
            if not request.result.done():
                request.result.set_result(False)

    def decide(self, packet, peer_uid):
        if peer_uid != 0:
            return {'ok': False, 'error': 'forbidden'}
        current = self._active()
        if packet == {'op': 'current'}:
            return {'ok': True, 'request': current.public() if current else None}
        if (not isinstance(packet, dict) or set(packet) != {'op','id','version','decision'}
                or packet['op'] != 'decision' or packet['decision'] not in ('approve','reject')):
            return {'ok': False, 'error': 'invalid_request'}
        if (current is None or current.result.done() or packet['id'] != current.id
                or packet['version'] != current.version
                or getattr(current.owner, 'session_binding', None) != current.binding):
            return {'ok': False, 'error': 'stale_request'}
        self.pending = None
        current.result.set_result(packet['decision'] == 'approve')
        return {'ok': True, 'accepted': True}

    async def local_session(self, packet, uid):
        if uid != 0 or self._active() is not None:
            return {"ok": False}
        gw=getattr(self,'gateway',None)
        registry=getattr(gw,'controllers',None)
        channels=list(reversed(registry.values())) if registry is not None else [getattr(gw,'controller',None)]
        channels=[c for c in channels if c and not c.closing and c.principal]
        snapshot=hashlib.sha256(json.dumps(sorted(c.display_id for c in channels)).encode()).hexdigest()
        if packet.get('op')=='disconnect_all':
            if not channels or packet!={'op':'disconnect_all','snapshot':snapshot}:return {'ok':False}
            await asyncio.gather(*(asyncio.shield(c.close('revoked')) for c in channels))
            return {'ok':True}
        many=packet.get('op')=='sessions'
        if many:
            if set(packet)-{'op','id','step'} or type(packet.get('step',0)) is not int or packet.get('step',0) not in (0,1,-1):
                return {'ok':False}
            if 'id' in packet and (not isinstance(packet['id'],str) or not 1<=len(packet['id'])<=64):
                return {'ok':False}
        elif packet!={'op':'session'}:
            if set(packet)!={'op','id'} or packet.get('op')!='disconnect':
                return {'ok':False}
            target=next((c for c in channels if c.display_id==packet['id']),None)
            if not target:
                return {'ok':False}
            await asyncio.shield(target.close('revoked'))
            return {'ok':True}
        if not channels:
            return {'ok':True,'session':None}
        idx=next((i for i,c in enumerate(channels) if c.display_id==packet.get('id')),None)
        idx=0 if idx is None else (idx+packet.get('step',0))%len(channels)
        channel=channels[idx]
        user=channel.principal
        info=dict(id=channel.display_id,user=(user.email or user.username)[:128],
                  role=user.role,ip=str(channel.source)[:45],
                  minutes=int((time.monotonic()-channel.authorized_at)/60))
        if many:
            info.update(account_id=getattr(user,'user_id',None),snapshot=snapshot,total=len(channels),position=idx,visit=getattr(user,'auth_kind',None)=='physical_visit',
                        joined=getattr(channel,'joined_ns',0))
        return {'ok':True,'session':info}

    async def _client(self, reader, writer):
        try:
            peer = writer.get_extra_info('socket').getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, uid, _ = struct.unpack('3i', peer)
            async with asyncio.timeout(3) as deadline:
                data = await reader.readline()
                packet = json.loads(data) if data.endswith(b'\n') and len(data) <= 4096 else None
                if packet == {"op":"visitors"} and uid==0:
                    deadline.reschedule(None)
                    await self.gateway.visitors.panel(reader,writer,uid)
                    return
                if uid==0 and isinstance(packet,dict) and packet.get("op")=="devices":
                    cfg=self.gateway.config
                    url=cfg.exchange_base.rstrip('/')+'/api/guard/devices'
                    async with self.gateway.http.post(url,headers=cfg.exchange_headers,json=packet,allow_redirects=False) as response:
                        result=await response.json() if response.status==200 else {"ok":False}
                elif packet == {"op":"desk_notice"} and uid==0:
                    feed=self.gateway.lcd_events
                    result = {"ok":True,"notice":self.gateway.visitors.desk_notice(),
                              "activity":list(feed.values())}
                    feed.clear()
                elif isinstance(packet, dict) and packet.get("op") in ("session", "sessions", "disconnect","disconnect_all"):
                    result = await self.local_session(packet, uid)
                else:
                    result = self.decide(packet, uid)
                writer.write((json.dumps(result, separators=(',', ':')) + '\n').encode())
                await writer.drain()
        except (ValueError, OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()
