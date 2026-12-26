"""At-most-once HID reset through the vendor's loopback administration API.

The vendor closes/reopens its own HID handles and preserves the selected USB
mode. A bounded HTTP timeout is an UNKNOWN outcome, never proof of failure:
the durable marker keeps later USB operations out until local reconciliation.
"""

import copy
import http.client
import json
import os
from pathlib import Path
import secrets
import ssl
import threading
import time

import nanokvm_control as control
import nanokvm_hid as hid


NAMES = frozenset({'hid_status', 'reset_hid', 'hid_reset_status'})
GADGET = Path('/sys/kernel/config/usb_gadget/g0')
MODE_FLAG = Path('/dev/shm/tmp/hid_only')
PUBLIC_CERT = '/etc/kvm/server.crt'
TERMINAL = frozenset({'completed', 'completed_not_ready', 'blocked', 'outcome_unknown'})


def _schema(properties=None, required=()):
    return {'type': 'object', 'properties': properties or {}, 'required': list(required),
            'additionalProperties': False}


_ID = {'instance': {'type': 'string'}, 'sequence': {'type': 'integer', 'minimum': 1}}
TOOLS = [
    {'name': 'hid_status', 'description': 'Read HID mode, USB reset operation identity and readiness metadata. '
     'Use instance and next_sequence for one reset_hid request.', 'inputSchema': _schema(),
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
    {'name': 'reset_hid', 'description': 'Restart only the NanoKVM USB/HID gadget through the vendor service. '
     'Preserves USB mode, rejects active USB jobs or mounted media, and returns an at-most-once operation. '
     'Read hid_reset_status after acceptance; never retry an unknown outcome with a new ID.',
     'inputSchema': _schema(_ID, _ID),
     'annotations': {'readOnlyHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    {'name': 'hid_reset_status', 'description': 'Read the result of the same HID reset operation without resetting again.',
     'inputSchema': _schema(_ID, _ID),
     'annotations': {'readOnlyHint': True, 'openWorldHint': False}},
]


def vendor_reset():
    context = ssl.create_default_context(cafile=PUBLIC_CERT)
    # Only hard-coded loopback is used. Trust is the device's own public cert,
    # not a global insecure TLS setting or a copied browser credential.
    context.check_hostname = False
    conn = http.client.HTTPSConnection('127.0.0.1', context=context, timeout=12)
    try:
        conn.request('POST', '/api/hid/reset', body=b'{}', headers={'Content-Type': 'application/json'})
        response = conn.getresponse()
        raw = response.read(8193)
        if len(raw) > 8192:
            raise ValueError('vendor_response_oversized')
        value = json.loads(raw)
        if response.status != 200 or not isinstance(value, dict) or value.get('code') != 0:
            raise ValueError('vendor_reset_not_confirmed')
    finally:
        conn.close()


def mode():
    return 'hid-only' if MODE_FLAG.exists() else 'normal'


def mounted_media():
    functions = GADGET / 'functions'
    stores = [p for p in functions.iterdir() if p.name.startswith('mass_storage.')]
    if not stores and mode() == 'normal':
        raise ValueError('USB mass-storage state could not be verified')
    files = []
    for store in stores:
        luns = [p for p in store.iterdir() if p.name.startswith('lun.')]
        if not luns:
            raise ValueError('USB mass-storage LUN state could not be verified')
        for lun in luns:
            path = lun / 'file'
            path.stat()  # An unreadable or missing LUN never means unmounted.
            files.append(path)
    # Do not return user disk/image paths in tool results.
    return sum(bool(p.read_text().strip()) for p in files)


def neutral_probe():
    result = {}
    for label, endpoint, length in (
        ('keyboard', lambda: hid.endpoint(0, 8, b'\x05\x01\x09\x06\xa1\x01'), 8),
        ('relative_mouse', hid.mouse, 4),
    ):
        try:
            with endpoint() as fd:
                elapsed = hid.neutral(fd, length)
            result[label] = {'handle_open': True, 'neutral_report_accepted': True, 'endpointMs': elapsed}
        except (OSError, ValueError):
            result[label] = {'neutral_report_accepted': False}
    return result


class ResetManager:
    def __init__(self, state_dir=None, *, reset=vendor_reset, guard=control.reset_guard,
                 probe=neutral_probe, get_mode=mode, media=mounted_media):
        self.root = Path(state_dir) if state_dir else control.STATE
        self.path = self.root / 'hid-reset.json'
        self.marker = self.root / 'reset-uncertain.json'
        self.reset, self.guard, self.probe = reset, guard, probe
        self.get_mode, self.media = get_mode, media
        self.lock = threading.Lock()
        self.worker = None
        if self.path.exists():
            self.state = json.loads(self.path.read_text())
            if (not isinstance(self.state.get('instance'), str) or
                    type(self.state.get('sequence')) is not int or
                    not isinstance(self.state.get('results'), dict)):
                raise ValueError('Invalid HID reset journal')
            for value in self.state['results'].values():
                if value.get('state') not in TERMINAL:
                    value.update(state='outcome_unknown', ready=False,
                                 message='Broker restarted before reset completion was recorded')
                    control.atomic_json(self.marker, {'reason': 'reset_completion_unknown'}, 0o640)
            self._save()
            if self.marker.exists():
                marked = json.loads(self.marker.read_text())
                completed = self.state['results'].get(str(marked.get('sequence')))
                if (marked.get('instance') == self.state['instance'] and completed and
                        completed.get('state') in {'completed', 'completed_not_ready'} and
                        completed.get('reset_executed') is True):
                    # Recovery after completion was durable but the final
                    # marker unlink did not survive a crash.
                    self.marker.unlink()
                    fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
        else:
            self.state = {'instance': secrets.token_hex(16), 'sequence': 0, 'results': {}}
            self._save()

    def _save(self):
        control.atomic_json(self.path, self.state, 0o640)

    def _identity(self, args):
        if (not isinstance(args, dict) or set(args) != {'instance', 'sequence'} or
                not isinstance(args.get('instance'), str) or
                not secrets.compare_digest(args['instance'], self.state['instance']) or
                type(args.get('sequence')) is not int or args['sequence'] < 1):
            raise ValueError('Use the instance and next_sequence returned by hid_status')
        return str(args['sequence'])

    def status(self):
        with self.lock:
            info = {'instance': self.state['instance'], 'next_sequence': self.state['sequence'] + 1,
                    'mode': self.get_mode(), 'reset_outcome_unknown': self.marker.exists(),
                    'active': bool(self.worker and self.worker.is_alive()),
                    'ready': None, 'readiness_requires_reset_probe': True,
                    'usb': hid.usb_status()}
            if self.state['sequence']:
                info['last_operation'] = copy.deepcopy(self.state['results'].get(str(self.state['sequence'])))
            return info

    def lookup(self, args):
        with self.lock:
            key = self._identity(args)
            value = self.state['results'].get(key)
            if value is None:
                raise ValueError('Unknown or retired reset operation; it will not be replayed')
            return copy.deepcopy(value)

    def submit(self, args):
        with self.lock:
            key = self._identity(args)
            if key in self.state['results']:
                return copy.deepcopy(self.state['results'][key])
            if args['sequence'] != self.state['sequence'] + 1:
                raise ValueError('Out-of-order or retired reset operation')
            if self.marker.exists():
                raise ValueError('Previous USB reset outcome is unknown; do not repeat it')
            if self.worker and self.worker.is_alive():
                raise ValueError('Another reset is still running')
            value = {'instance': self.state['instance'], 'sequence': args['sequence'], 'state': 'accepted',
                     'reset_requested': False, 'reset_executed': None, 'ready': False}
            previous = self.state
            self.state = copy.deepcopy(previous)
            self.state['sequence'] = args['sequence']
            self.state['results'][key] = value
            # High-water sequence is durable even when old detail is retired.
            for old in sorted(self.state['results'], key=int)[:-32]:
                del self.state['results'][old]
            try:
                self._save()
            except Exception:
                self.state = previous
                raise ValueError('HID reset journal could not be committed; no reset was requested') from None
            self.worker = threading.Thread(target=self._run, args=(key,), daemon=True, name='hid-reset')
            self.worker.start()
            return copy.deepcopy(value)

    def _update(self, key, **changes):
        with self.lock:
            self.state['results'][key].update(changes)
            self._save()

    def _run(self, key):
        requested = False
        try:
            with self.guard():
                before = self.get_mode()
                if self.media():
                    raise ValueError('USB media is mounted; reset was not started')
                self._update(key, state='running', mode_before=before)
                # Durable uncertainty begins BEFORE submitting the vendor RPC.
                control.atomic_json(self.marker, {'instance': self.state['instance'], 'sequence': int(key)}, 0o640)
                self._update(key, reset_requested=True)
                requested = True
                try:
                    self.reset()
                except Exception:
                    self._update(key, state='outcome_unknown', reset_executed=None,
                                 message='Vendor reset did not confirm; no automatic replay is permitted')
                    return
                checks = self.probe()
                after = self.get_mode()
                ready = (after == before and all(v.get('neutral_report_accepted') for v in checks.values())
                         and set(checks) == {'keyboard', 'relative_mouse'})
                self._update(key, state='completed' if ready else 'completed_not_ready',
                             reset_executed=True, mode_after=after, ready=ready, channels=checks,
                             message='Neutral USB reports accepted; Windows action still needs visual verification'
                             if ready else 'Vendor reset completed; host HID readiness was not confirmed')
                self.marker.unlink(missing_ok=True)
                fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except Exception as error:
            self._update(key, state='outcome_unknown' if requested else 'blocked', ready=False,
                         message='Local reset completion requires review' if requested else str(error)[:220])


_MANAGER = None
_INIT_LOCK = threading.Lock()


def action(name, args):
    global _MANAGER
    with _INIT_LOCK:
        if _MANAGER is None:
            _MANAGER = ResetManager()
    if name == 'hid_status':
        if args:
            raise ValueError('hid_status has no arguments')
        return _MANAGER.status()
    if name == 'reset_hid':
        return _MANAGER.submit(args)
    if name == 'hid_reset_status':
        return _MANAGER.lookup(args)
    raise ValueError('Unknown HID reset action')
