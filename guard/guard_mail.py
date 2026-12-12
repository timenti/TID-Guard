"""Delivery-only machine client. Local KVM owns every identity and mail proof.

Retries retain the exact operation and mail body. A relay acknowledgement is only
delivery acknowledgement; it never authenticates a browser or consumes a code.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import re
import socket
import time
import uuid

import aiohttp

from guard_auth import AuthError


import os
RELAY_HOST = os.environ.get("TID_MAIL_HOST", "")
if RELAY_HOST and not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,250}[a-z0-9]", RELAY_HOST):
    raise ValueError("Invalid relay host")
MAIL_URL = "https://" + RELAY_HOST + "/functions/v1/kvm-mail"
MAIL_PATH = '/functions/v1/kvm-mail'
MAX_REQUEST = 4096
MAX_RESPONSE = 32768
PURPOSES = frozenset({'owner_enroll', 'guest_enroll', 'owner_recover',
                      'guest_recover', 'password_reset'})
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z')
BINDING = re.compile(r'[A-Za-z0-9_-]{32,128}\Z')
EMAIL = re.compile(r'[^\s@\x00-\x1f\x7f]+@[^\s@\x00-\x1f\x7f]+\.[^\s@\x00-\x1f\x7f]+\Z')
CODE = re.compile(r'[0-9]{6}\Z')


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate relay field')
        result[key] = value
    return result


def _constant(_):
    raise ValueError('Non-JSON relay value')


class MailClient:
    def __init__(self, device_id, private_key, *, timeout=15, retries=2):
        if not isinstance(device_id, str) or not UUID.fullmatch(device_id):
            raise ValueError('Invalid registered device ID')
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 2:
            raise ValueError('Invalid delivery retry limit')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Invalid delivery timeout')
        if not RELAY_HOST:
            raise ValueError("Configure TID_MAIL_HOST for your own relay")
        self.device_id = device_id
        self.private_key = Path(private_key)
        self.timeout, self.retries = timeout, retries
        self.session = None

    async def start(self):
        if self.session is None:
            self.session = aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                connector=aiohttp.TCPConnector(limit=8, family=socket.AF_INET))

    async def close(self):
        if self.session is not None:
            session, self.session = self.session, None
            await session.close()

    async def _sign(self, canonical):
        try:
            process = await asyncio.create_subprocess_exec(
                '/usr/bin/openssl', 'dgst', '-sha256', '-sign', str(self.private_key),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            raise AuthError('mail_unavailable') from None
        try:
            signature, _ = await asyncio.wait_for(process.communicate(canonical), timeout=5)
        except BaseException as error:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            if isinstance(error, (asyncio.TimeoutError, OSError)):
                raise AuthError('mail_unavailable') from None
            raise
        if process.returncode or len(signature) != 384:
            raise AuthError('mail_unavailable')
        return base64.b64encode(signature).decode('ascii')

    async def send_code(self, binding, purpose, email, code, operation_id):
        """Deliver one existing local challenge; never generate or renew one."""
        if (not isinstance(binding, str) or not BINDING.fullmatch(binding)
                or not isinstance(purpose, str) or purpose not in PURPOSES
                or not isinstance(operation_id, str) or not UUID.fullmatch(operation_id)
                or not isinstance(email, str) or not 3 <= len(email) <= 254
                or not email.isascii() or email != email.strip().lower() or not EMAIL.fullmatch(email)
                or not isinstance(code, str) or not CODE.fullmatch(code)):
            raise AuthError('mail_unavailable')
        payload = {'op': 'send-code', 'device_id': self.device_id,
                   'operation_id': operation_id, 'binding': binding,
                   'purpose': purpose, 'email': email, 'code': code}
        raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        if len(raw) > MAX_REQUEST:
            raise AuthError('mail_unavailable')
        try:
            await self.start()
            for attempt in range(self.retries + 1):
                timestamp, nonce = str(int(time.time())), str(uuid.uuid4())
                canonical = (f'POST\n{MAIL_PATH}\n{timestamp}\n{nonce}\n'
                             f'{hashlib.sha256(raw).hexdigest()}').encode('ascii')
                headers = {'Content-Type': 'application/json', 'X-KVM-Device': self.device_id,
                           'X-KVM-Timestamp': timestamp, 'X-KVM-Nonce': nonce,
                           'X-KVM-Signature': await self._sign(canonical)}
                try:
                    async with self.session.post(MAIL_URL, data=raw, headers=headers,
                                                 allow_redirects=False) as response:
                        if response.status >= 500 or response.status == 429:
                            raise aiohttp.ClientConnectionError('Delivery unavailable')
                        if response.status != 200:
                            raise AuthError('mail_unavailable')
                        data = bytearray()
                        async for chunk in response.content.iter_chunked(8192):
                            data.extend(chunk)
                            if len(data) > MAX_RESPONSE:
                                raise AuthError('mail_unavailable')
                        try:
                            result = json.loads(data.decode('utf-8'), object_pairs_hook=_object,
                                                parse_constant=_constant)
                        except (ValueError, UnicodeError, RecursionError):
                            raise AuthError('mail_unavailable') from None
                        if (not isinstance(result, dict)
                                or set(result) != {'ok', 'operation_id', 'binding'}
                                or result['ok'] is not True
                                or result['operation_id'] != operation_id
                                or result['binding'] != binding):
                            raise AuthError('mail_unavailable')
                        return None
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    if attempt == self.retries:
                        raise AuthError('mail_unavailable') from None
                    await asyncio.sleep(0.15 * (attempt + 1))
        finally:
            payload.pop('code', None)
            raw = b''
