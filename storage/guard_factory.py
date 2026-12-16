"""Verify AMD Pluton endorsement certificates and bind them to a pinned AK.

The public trust bundle contains only factory CAs from Microsoft TrustedTpm.cab.
No client-provided anchor, OS trust store, AIA lookup or certificate cache.
"""
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import hmac
from pathlib import Path
import secrets
import struct

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
try:
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:
    from cryptography.hazmat.primitives.ciphers.modes import CFB

import guard_tpm as t

INVALID = (ValueError, TypeError, OverflowError, InvalidSignature, UnsupportedAlgorithm,
           x509.ExtensionNotFound, x509.DuplicateExtension, x509.UnsupportedGeneralNameType)
BUNDLE = 'da6a231bcef97af321a085c7d1e3b74390a8dd64a6d4d9c263b5a7d440d752e9'
EK = x509.ObjectIdentifier('2.23.133.8.1')
TCG_VENDOR = x509.ObjectIdentifier('2.23.133.2.1')
TCG_MODEL = x509.ObjectIdentifier('2.23.133.2.2')


@lru_cache(maxsize=1)
def anchors():
    data = Path(__file__).with_name('amd-pluton.txt').read_bytes().replace(b'\r\n', b'\n')
    t.check(hashlib.sha256(data).hexdigest() == BUNDLE)
    return x509.load_pem_x509_certificates(data)


def extension(cert, cls):
    return cert.extensions.get_extension_for_class(cls).value


def check_path(chain, now):
    """Fixed profile: EK -> firmware -> chip -> product -> global -> AMD R4."""
    at = datetime.fromtimestamp(now, timezone.utc)
    for depth, cert in enumerate(chain):
        t.check(cert.not_valid_before_utc <= at < cert.not_valid_after_utc)
        t.check(cert.signature_hash_algorithm.name in ('sha256', 'sha384', 'sha512'))
        for ext in cert.extensions:
            if ext.critical:
                t.check(isinstance(ext.value, (x509.BasicConstraints, x509.KeyUsage,
                                              x509.SubjectAlternativeName, x509.ExtendedKeyUsage)))
            if isinstance(ext.value, x509.ExtendedKeyUsage):
                t.check(EK in ext.value)
            t.check(not isinstance(ext.value, x509.NameConstraints))
        bc = extension(cert, x509.BasicConstraints)
        ku = extension(cert, x509.KeyUsage)
        if depth:
            t.check(bc.ca and ku.key_cert_sign)
            t.check(bc.path_length is None or bc.path_length >= depth-1)
            if depth <= 3:
                t.check(EK in extension(cert, x509.ExtendedKeyUsage))
        else:
            t.check(not bc.ca and not ku.key_cert_sign and not ku.digital_signature)
            t.check(ku.key_encipherment or ku.key_agreement)
            t.check(EK in extension(cert, x509.ExtendedKeyUsage))
        issuer = chain[min(depth+1,len(chain)-1)]
        if depth < 3:
            aki = extension(cert, x509.AuthorityKeyIdentifier).key_identifier
            ski = extension(issuer, x509.SubjectKeyIdentifier).digest
            t.check(aki and hmac.compare_digest(aki, ski))
        if depth == 0 and cert.issuer != issuer.subject:
            # Only the observed Pluton SVN04 -> SVN06 name change. Require the
            # same complete DN except that CN, same key ID and valid signature.
            cn = x509.NameOID.COMMON_NAME
            before, after = list(cert.issuer), list(issuer.subject)
            t.check(len(before) == len(after) and before[:-1] == after[:-1])
            t.check(before[-1] == x509.NameAttribute(cn,'PLUTON Firmware SVN04'))
            t.check(after[-1] == x509.NameAttribute(cn,'PLUTON Firmware SVN06'))
            key = issuer.public_key()
            t.check(isinstance(key, ec.EllipticCurvePublicKey))
            t.check(cert.signature_algorithm_oid == x509.SignatureAlgorithmOID.ECDSA_WITH_SHA384)
            key.verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(hashes.SHA384()))
        else:
            cert.verify_directly_issued_by(issuer)


def certificate(data, now):
    encoded = data.get('certs')
    t.check(isinstance(encoded,list) and len(encoded)==3)
    leaf, fw, chip = [x509.load_der_x509_certificate(t.decode(b, 2048)) for b in encoded]
    if fw.subject == chip.issuer:
        fw, chip = chip, fw
    t.check(chip.subject == fw.issuer)
    root, factory, *products = anchors()
    matches = [p for p in products if p.subject == chip.issuer]
    t.check(len(matches) == 1)
    chain = [leaf, fw, chip, matches[0], factory, root]
    check_path(chain, now)
    alt = extension(leaf, x509.SubjectAlternativeName)
    names = alt.get_values_for_type(x509.DirectoryName)
    t.check(len(names)==1)
    identity = {a.oid:a.value for a in names[0]}
    t.check(identity.get(TCG_VENDOR)=='id:4D534654' and identity.get(TCG_MODEL)=='Pluton.TPM.A')
    key = leaf.public_key()
    t.check(isinstance(key,rsa.RSAPublicKey) and key.key_size==2048 and key.public_numbers().e==65537)
    return key, leaf.issuer != fw.subject, int(min(c.not_valid_after_utc.timestamp() for c in chain))


def make_credential(ek, ak):
    """TCG TPM2_MakeCredential, low-range RSA EK, SHA-256, AES-128-CFB."""
    t.public_area(ak, True)
    seed, secret = secrets.token_bytes(32), secrets.token_bytes(32)
    encrypted_seed = ek.encrypt(seed, padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=b'IDENTITY\0'))
    identity = t.name(ak)

    def kdf(label, context, bits):
        buf = struct.pack('>I', 1) + label + b'\0' + context + struct.pack('>I', bits)
        return hmac.digest(seed, buf, 'sha256')[:bits//8]

    cipher = Cipher(algorithms.AES(kdf(b'STORAGE', identity, 128)), CFB(bytes(16))).encryptor()
    encrypted = cipher.update(t.tpm2b(secret)) + cipher.finalize()
    integrity = hmac.digest(kdf(b'INTEGRITY', b'', 256), encrypted + identity, 'sha256')
    return t.tpm2b(t.tpm2b(integrity) + encrypted) + t.tpm2b(encrypted_seed), secret


def exchange(db, row, data, now):
    # Before the physical swipe the candidate is bound to the consumed ticket.
    # A renewal must instead match the permanent pin.
    did, mount = row['id'], data['mount']
    ak = t.decode(data.get('ak'), 312)
    pin = t.fingerprint(row, ak)
    if row['state']=='pair':
        t.check(row['mount']==mount and row['ticket'] is None and row['until']>now)
        t.check(db.execute("""SELECT 1 FROM tpm_sessions WHERE device=? AND mount=?
                              AND pin=? AND pub=? AND expires>?""",
                           (did,mount,pin,row['pub'],now)).fetchone())
    else:
        t.check(row['state']=='active')
        t.check(db.execute('SELECT 1 FROM tpm_pins WHERE device=? AND pin=?',(did,pin)).fetchone())
    if data['action']=='ek_begin':
        ek, alias, valid_until = certificate(data, now)
        challenge, secret = make_credential(ek, ak)
        expected = t.sha(b'TID-EK1|' + secret + did.encode() + mount.encode() + ak)
        db.execute('INSERT OR REPLACE INTO ek_pending VALUES(?,?,?,?,?,?)',
                   (did, mount, pin, expected, now+60, valid_until))
        return dict(ek_chain=True, ek_alias=alias, credential=t.encode(challenge))
    proof = db.execute("""SELECT expected, valid_until FROM ek_pending
                          WHERE device=? AND mount=? AND pin=? AND expires>? AND valid_until>?""",
                       (did, mount, pin, now, now)).fetchone()
    t.check(proof is not None)
    # Certify the same signing key with the restricted AK using a nonce only
    # the TPM in possession of the EK and that AK should be able to produce.
    t.check(t.verify_evidence(row, data, proof[0]) == pin)
    db.execute('DELETE FROM ek_pending WHERE device=?',(did,))
    db.execute('INSERT OR REPLACE INTO ek_verified VALUES(?,?,?,?)',(did,pin,now,proof[1]))
    return dict(ek_verified=True, ek_until=proof[1])
