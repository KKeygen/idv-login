"""Verify cloud configurations through the pinned recovery root."""
import base64
import binascii
import json
import os
import tempfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


RECOVERY_ROOT_PUBLIC_KEY_PEM = b'-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEeJIRgqVMJv4Eru/C+2pn8jgb2ZUZ\n5RRz/+5+hg6c6BZC8ZcFr7ezY3fgDmpoV7S8pyMQuDUUhp/+pZuscLXy+w==\n-----END PUBLIC KEY-----\n'
KEYRING_DOMAIN = b'IDV-CLOUD-KEYRING-V1\0'

SIGNATURE_DOMAIN = b'IDV-CLOUD-CONFIG-V1\0'


def signatures_required():
    return True


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_number(_value):
    raise ValueError('non-finite JSON number')


def canonical_cloud_config(data):
    """Parse strict JSON and return the signature record and canonical bytes."""
    parsed = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_object,
                        parse_constant=_reject_number)
    if not isinstance(parsed, dict):
        raise ValueError('cloud configuration must be an object')
    record = parsed.pop('_signature')
    if not isinstance(record, dict) or set(record) != {'alg', 'value'} or record['alg'] != 'ECDSA-P256-SHA256-DER':
        raise ValueError('invalid cloud signature record')
    if not isinstance(record['value'], str):
        raise ValueError('invalid cloud signature value')
    canonical = json.dumps(parsed, sort_keys=True, separators=(',', ':'),
                           ensure_ascii=False, allow_nan=False).encode('utf-8')
    return record['value'], canonical


def _public_key(pem):
    if isinstance(pem, str):
        pem = pem.encode('ascii')
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError('expected a P-256 public key')
    return key


def verified_keyring(record, previous=None):
    """A root-signed, complete replacement of the authorized signing keys."""
    if not isinstance(record, dict) or set(record) != {'version', 'keys', '_signature'}:
        raise ValueError('invalid signing keyring')
    if type(record['version']) is not int or record['version'] < 1:
        raise ValueError('invalid keyring version')
    keys = record['keys']
    if not isinstance(keys, list) or not 1 <= len(keys) <= 16 or not all(isinstance(k, str) for k in keys):
        raise ValueError('invalid authorized keys')
    signature, canonical = canonical_cloud_config(json.dumps(record, ensure_ascii=False).encode('utf-8'))
    _public_key(RECOVERY_ROOT_PUBLIC_KEY_PEM).verify(
        base64.b64decode(signature, validate=True), KEYRING_DOMAIN + canonical, ec.ECDSA(hashes.SHA256()))
    parsed = [_public_key(pem) for pem in keys]
    identifiers = [key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                   for key in parsed]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('duplicate authorized key')
    if previous is not None:
        if record['version'] < previous['version']:
            raise ValueError('signing keyring rollback')
        if record['version'] == previous['version'] and canonical != canonical_cloud_config(
                json.dumps(previous, ensure_ascii=False).encode('utf-8'))[1]:
            raise ValueError('conflicting signing keyring at the same version')
    return parsed


def verify_cloud_config(data, *, trusted_keyring=None):
    """Verify the complete configuration using root-authorized signing keys."""
    try:
        if not isinstance(data, bytes):
            return False
        signature, canonical = canonical_cloud_config(data)
        keys = verified_keyring(json.loads(canonical)['signing_keys'], trusted_keyring)
        decoded = base64.b64decode(signature, validate=True)
        for key in keys:
            try:
                key.verify(decoded, SIGNATURE_DOMAIN + canonical, ec.ECDSA(hashes.SHA256()))
                return True
            except InvalidSignature:
                pass
        return False
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error, InvalidSignature):
        return False


def write_signed_json(path, value):
    """Atomic public metadata writes, also usable by the historical backports."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix='.cloud-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
