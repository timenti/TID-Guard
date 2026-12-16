"""TPM2_Certify with independently pinned Windows Platform Provider AKs."""
import base64
import hashlib
import hmac
import secrets
import struct
import sqlite3
import time



def check(ok):
    if not ok:
        raise ValueError('invalid TPM evidence')


def encode(raw):
    return base64.b64encode(raw).decode('ascii')


def decode(text, size):
    check(isinstance(text, str) and 0 < len(text) <= 4*((size+2)//3))
    raw = base64.b64decode(text, validate=True)
    check(len(raw) <= size and encode(raw) == text)
    return raw


def sha(raw):
    return hashlib.sha256(raw).digest()


def tpm2b(raw):
    return struct.pack('>H', len(raw)) + raw


def name(area):
    return b'\x00\x0b' + sha(area)


def public_rsa(modulus):
    check(len(modulus) == 256 and modulus[0] & 128 and modulus[-1] & 1)
    from cryptography.hazmat.primitives.asymmetric import rsa
    return rsa.RSAPublicNumbers(65537, int.from_bytes(modulus, 'big')).public_key()


def public_area(area, restricted):
    # TPMT_PUBLIC with SHA-256 name, fixedTPM, fixedParent,
    # sensitiveDataOrigin, sign, no decrypt or duplication.
    check(278 <= len(area) <= 312)
    alg, hash_id, flags, policy_size = struct.unpack_from('>HHIH', area)
    check((alg, hash_id) == (1, 11) and policy_size in (0, 32))
    check((flags & 0x70032) == (0x50032 if restricted else 0x40032))
    pos = 10 + policy_size
    scheme = b'\x00\x10' + (b'\x00\x14\x00\x0b' if restricted else b'\x00\x10')
    check(area[pos:pos+len(scheme)] == scheme)
    pos += len(scheme)
    bits, exponent, length = struct.unpack_from('>HIH', area, pos)
    check(bits == 2048 and exponent in (0, 65537) and length == 256)
    return public_rsa(area[pos+8:])


def certify(ak, subject, signed, signature, nonce, signing_key):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    authority = public_area(ak, True)
    public_area(subject, False)
    check(len(signature) == 256 and len(signed) == 173)
    check(hmac.compare_digest(subject[-256:], signing_key))
    check(signed[:10] == bytes.fromhex('ff54434780170022000b'))
    check(hmac.compare_digest(signed[42:76], tpm2b(nonce)))
    check(hmac.compare_digest(signed[101:137], tpm2b(name(subject))))
    check(signed[137:141] == bytes.fromhex('0022000b'))
    authority.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())


def fingerprint(row, ak):
    return sha(b'TID-PIN1|' + row['id'].encode('ascii') + decode(row['pub'], 256) + ak).hex()


def policy(db, row, mount, now):
    pin = db.execute('SELECT pin FROM tpm_pins WHERE device=?', (row['id'],)).fetchone()
    if not pin:
        return dict(tpm_required=False, tpm_verified=False)
    valid = db.execute("""SELECT 1 FROM tpm_sessions WHERE device=? AND mount=?
                          AND pin=? AND pub=? AND expires>?""",
                       (row['id'], mount, pin[0], row['pub'], now)).fetchone()
    return dict(tpm_required=True, tpm_verified=bool(valid))


def factory_verified(db, device, now):
    return bool(db.execute("""SELECT 1 FROM ek_verified JOIN tpm_pins USING(device,pin)
                              WHERE device=? AND verified<=? AND valid_until>?""",
                           (device, now, now)).fetchone())


def allowed(db, row, mount, now):
    state = policy(db, row, mount, now)
    return state['tpm_required'] and state['tpm_verified'] and factory_verified(db, row['id'], now)


def verify_evidence(row, data, nonce):
    ak = decode(data.get('ak'), 312)
    certify(ak, decode(data.get('subject'), 312), decode(data.get('signed'), 173),
            decode(data.get('signature'), 256), nonce, decode(row['pub'], 256))
    return fingerprint(row, ak)


def stage_pair(db, data, expires):
    """The one-use random ticket challenges both keys before showing any approval."""
    did, mount = data['id'], data['mount']
    nonce = sha(('TID-PAIR2|' + did + '|' + mount + '|' + data['ticket']).encode('ascii'))
    pub = data['key']
    pin = verify_evidence(dict(id=did, pub=pub), data, nonce)
    # Return the salt only after the AK and signing key are committed. The
    # trusted Windows client computes its own display code from the local AK.
    salt = secrets.token_hex(16)
    raw = sha(('TID-CHECK2|' + pin + '|' + salt).encode('ascii'))
    code = '%06d' % (int.from_bytes(raw[:4], 'big') % 1000000)
    db.execute('INSERT INTO tpm_sessions VALUES(?,?,?,?,?)', (did, mount, pin, pub, expires))
    return salt, code


def confirm_pair(db, row, now, until):
    # This function is called exclusively by the physical approval path.
    did = row['id']
    entry = db.execute("""SELECT pin FROM tpm_sessions WHERE device=? AND mount=?
                          AND pub=? AND expires>?""", (did, row['mount'], row['pub'], now)).fetchone()
    if not entry or row['state'] != 'pending':
        return False
    if not db.execute("""SELECT 1 FROM ek_verified WHERE device=? AND pin=?
                         AND verified<=? AND valid_until>?""", (did, entry[0], now, now)).fetchone():
        return False
    db.execute('INSERT INTO tpm_pins VALUES(?,?)', (did, entry[0]))
    db.execute('UPDATE tpm_sessions SET expires=? WHERE device=? AND mount=?',
               (until, did, row['mount']))
    db.execute("INSERT INTO history(stamp,device,action,ip) VALUES(?,?,'tpm_pin','')", (now, did))
    return True


def exchange(db, row, data, now):
    did, mount = row['id'], data['mount']
    state = policy(db, row, mount, now)
    if data['action'] == 'challenge':
        nonce = secrets.token_bytes(32)
        db.execute('INSERT OR REPLACE INTO tpm_challenges VALUES(?,?,?,?,?)',
                   (did, mount, row['pub'], nonce, now+60))
        return dict(challenge=encode(nonce), **state)
    entry = db.execute("""SELECT nonce FROM tpm_challenges
                          WHERE device=? AND mount=? AND pub=? AND expires>?""",
                       (did, mount, row['pub'], now)).fetchone()
    check(entry is not None)
    pin = verify_evidence(row, data, entry[0])
    if state['tpm_required']:
        check(db.execute('SELECT 1 FROM tpm_pins WHERE device=? AND pin=?', (did, pin)).fetchone())
    db.execute('DELETE FROM tpm_challenges WHERE device=?', (did,))
    if not state['tpm_required']:
        # A self-supplied AK can only stage a candidate. Never authorize from this.
        db.execute('INSERT OR REPLACE INTO tpm_candidates VALUES(?,?,?,?)',
                   (did, pin, row['pub'], now+600))
        return dict(tpm_candidate=True, **state)
    # A probe must never evict a running mount. Keep one unapproved attempt.
    db.execute('DELETE FROM tpm_sessions WHERE device=? AND mount IS NOT ? AND mount IS NOT ?',
               (did, row['mount'], row['pending']))
    until = row['until'] if row['mount'] == mount and row['until'] > now else now+120
    db.execute('INSERT OR REPLACE INTO tpm_sessions VALUES(?,?,?,?,?)',
               (did, mount, pin, row['pub'], until))
    return policy(db, row, mount, now)


def enroll(db, pin, now):
    """Local administrator only. Fingerprint MUST come from a trusted local client."""
    check(len(pin) == 64 and bytes.fromhex(pin).hex() == pin)
    row = db.execute("""SELECT d.id FROM tpm_candidates t JOIN devices d ON d.id=t.device
                        WHERE t.pin=? AND t.expires>? AND t.pub=d.pub AND d.state='active'
                        AND d.kind='windows' AND d.pending IS NULL
                        AND (d.mount IS NULL OR d.until<=?)
                        AND NOT EXISTS (SELECT 1 FROM credentials WHERE device=d.id AND expires>?)""",
                     (pin, now, now, now)).fetchone()
    check(row is not None)
    did = row[0]
    db.execute('INSERT INTO tpm_pins VALUES(?,?)', (did, pin))
    db.execute('DELETE FROM tpm_candidates WHERE device=?', (did,))
    db.execute('DELETE FROM tpm_challenges WHERE device=?', (did,))
    db.execute("INSERT INTO history(stamp,device,action,ip) VALUES(?,?,'tpm_pin','')", (now, did))


if __name__ == '__main__':
    import sys
    from pathlib import Path
    if len(sys.argv) != 3 or sys.argv[1] != 'enroll':
        sys.exit('Usage: guard_tpm.py enroll <existing guard-devices.sqlite>  (fingerprint on stdin)')
    value = input().strip()
    try:
        with sqlite3.connect(Path(sys.argv[2]).resolve(strict=True).as_uri()+'?mode=rw', uri=True) as db:
            db.execute('BEGIN IMMEDIATE')
            enroll(db, value, int(time.time()))
    except (ValueError, sqlite3.Error):
        sys.exit('No matching idle device or pending enrollment. Nothing changed.')
    print('TPM attestation required for this Windows device.')
