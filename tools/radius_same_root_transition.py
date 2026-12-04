"""Activate or restore an approved same-root issuer from an operator console.

Coordinate the service maintenance window and regenerate RADIUS separately.
The existing RADIUS server leaf can continue on the retained issuer. The root
signing key and the operator passphrase never enter the unattended signer.
"""

import argparse
from datetime import timedelta
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from kaname.pki import PEM, PKIError, PKIService, describe, instant, issued_by, password_bytes, public_der, write_new
from kaname.radius_trust import advances_crl, authority_rows, validated_lists
from kaname.root_crl import RootCRLService
from kaname.vault import Vault


FILES = ('root-ca.pem', 'issuer-ca.pem', 'issuer-crl.pem', 'issuer-key.encrypted.pem')


def fingerprint(certificate_pem):
    return x509.load_pem_x509_certificate(certificate_pem).fingerprint(hashes.SHA256()).hex()


def private_directory(path):
    path = Path(path).absolute()
    if any(parent.is_symlink() for parent in (path, *path.parents)) or not path.is_dir():
        raise PKIError('PRIVATE_ISSUER_DIRECTORY_REQUIRED')
    if path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise PKIError('PRIVATE_ISSUER_DIRECTORY_REQUIRED')
    return path


def private_bytes(directory, name):
    descriptor = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as stream:
        file = os.fstat(stream.fileno())
        if (not stat.S_ISREG(file.st_mode) or file.st_uid != os.geteuid() or file.st_mode & 0o077
                or file.st_nlink != 1 or not 1 <= file.st_size <= 4 * 1024 * 1024):
            raise PKIError('UNSAFE_ISSUER_FILE')
        contents = stream.read(4 * 1024 * 1024 + 1)
        if len(contents) != file.st_size:
            raise PKIError('ISSUER_FILE_SIZE_CHANGED')
        return contents


def load_bundle(directory, expected_manifest):
    directory = private_directory(directory)
    raw = private_bytes(directory, 'manifest.json')
    if hashlib.sha256(raw).hexdigest() != expected_manifest:
        raise PKIError('ISSUER_MANIFEST_CHANGED')
    manifest = json.loads(raw)
    if manifest.get('version') != 1 or set(manifest.get('sha256', {})) != set(FILES):
        raise PKIError('INVALID_ISSUER_MANIFEST')
    files = {name: private_bytes(directory, name) for name in FILES}
    if any(hashlib.sha256(value).hexdigest() != manifest['sha256'][name] for name, value in files.items()):
        raise PKIError('ISSUER_BUNDLE_CONTENT_CHANGED')
    value = (files[FILES[0]], files[FILES[1]], files[FILES[2]], manifest['issuer_crl_number'])
    if fingerprint(value[0]) != manifest['root']['fingerprint_sha256'] or fingerprint(value[1]) != manifest['issuer']['fingerprint_sha256']:
        raise PKIError('ISSUER_BUNDLE_IDENTITY_CHANGED')
    return value, files[FILES[3]], manifest['predecessor_issuer_sha256']


def load_key(encrypted, issuer, password):
    key = serialization.load_pem_private_key(encrypted, password)
    if not isinstance(key, rsa.RSAPrivateKey) or public_der(key.public_key()) != public_der(issuer.public_key()):
        raise PKIError('ISSUER_KEY_MISMATCH')
    return key


def sign_next(db, issuer, key, prior, now):
    crl, number = prior
    rows = db.execute('''SELECT serial,revoked_at,reason,certificate FROM pki_certificates
                        WHERE revoked_at IS NOT NULL ORDER BY serial''')
    signed_rows = [(serial, at, reason) for serial, at, reason, pem in rows
                   if issued_by(issuer, serial, pem)]
    result = PKIService._build_crl(issuer, key, signed_rows, number + 1, now, previous=crl)
    if not advances_crl((result, number + 1), prior):
        raise PKIError('ISSUER_CRL_NOT_ADVANCED')
    return result.public_bytes(PEM), number + 1


def write_rollback(destination, material, encrypted, root, issuer, predecessor):
    path = Path(destination).absolute()
    private_directory(path.parent)
    files = dict(zip(FILES, (*material[:3], encrypted)))
    manifest = {'version': 1, 'root': describe(root), 'issuer': describe(issuer),
                'predecessor_issuer_sha256': predecessor, 'issuer_crl_number': material[3],
                'sha256': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}
    raw = (json.dumps(manifest, sort_keys=True) + '\n').encode()
    path.mkdir(mode=0o700)
    for name, data in files.items():
        write_new(path / name, data)
    write_new(path / 'manifest.json', raw)
    for entry in (*[path / name for name in FILES], path / 'manifest.json', path, path.parent):
        descriptor = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return hashlib.sha256(raw).hexdigest()


def audit(db, event, identifier):
    (revision,) = db.execute('SELECT revision FROM state WHERE id=1').fetchone()
    db.execute('INSERT INTO audit(event,revision) VALUES (?,?)', (f'{event}:{identifier}', revision))


def transition(state, source, expected_manifest, rollback, password, *, now=None):
    now = instant(now)
    password = password_bytes(password)
    successor, encrypted, expected_active = load_bundle(source, expected_manifest)
    target_fingerprint = fingerprint(successor[1])
    vault = Vault(state)
    if not (Path(state) / 'secret-store.key').is_file():
        raise PKIError('EXISTING_DEVICE_SIGNER_VAULT_REQUIRED')
    with RootCRLService(state).connect(write=True) as db:
        (active_fingerprint, active), *retained = authority_rows(db)
        if (active_fingerprint != expected_active or target_fingerprint == active_fingerprint
                or fingerprint(active[0]) != fingerprint(successor[0])):
            raise PKIError('UNEXPECTED_CURRENT_OR_SUCCESSOR_AUTHORITY')
        if retained and retained[0][0] != target_fingerprint:
            raise PKIError('UNRELATED_RETAINED_ISSUER')
        old_root, old_issuer, _, old_list = validated_lists(db, active, now)
        incoming = retained[0][1] if retained else successor
        root, issuer, _, incoming_list = validated_lists(db, incoming, now, expired_ok=True)
        if incoming[:2] != successor[:2] or root.public_bytes(PEM) != old_root.public_bytes(PEM):
            raise PKIError('ISSUER_MATERIAL_CHANGED')
        key = load_key(encrypted, issuer, password)
        old_encrypted, public_data = db.execute('SELECT issuer_key,public_data FROM pki_authority WHERE id=1').fetchone()
        old_key = load_key(old_encrypted, old_issuer, password)
        signer = db.execute('SELECT issuer_sha256,key_sealed FROM device_signer WHERE id=1').fetchone()
        if not signer or signer[0] != active_fingerprint:
            raise PKIError('EXPECTED_DEVICE_SIGNER_NOT_ENABLED')
        # Make sure the installed service account can use its existing vault.
        previous_online = serialization.load_pem_private_key(vault.open('device-issuer-key', signer[1]).encode(), None)
        if public_der(previous_online.public_key()) != public_der(old_key.public_key()):
            raise PKIError('EXISTING_ONLINE_SIGNER_MISMATCH')
        pem = key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        sealed = vault.seal('device-issuer-key', pem.decode('ascii'))
        if incoming_list[0].next_update_utc <= now + timedelta(hours=12):
            incoming = (*incoming[:2], *sign_next(db, issuer, key, incoming_list, now))
        # Retain the serving issuer with a fresh list, not one near its cutoff.
        active = (*active[:2], *sign_next(db, old_issuer, old_key, old_list, now))
        validated_lists(db, incoming, now)
        validated_lists(db, active, now)
        rollback_sha = write_rollback(rollback, active, old_encrypted, old_root, old_issuer, target_fingerprint)
        db.execute('''CREATE TABLE IF NOT EXISTS pki_retained_authorities (
            issuer_sha256 TEXT PRIMARY KEY, root_cert BLOB NOT NULL, issuer_cert BLOB NOT NULL,
            crl BLOB NOT NULL, crl_number INTEGER NOT NULL CHECK(crl_number>0))''')
        db.execute('DELETE FROM pki_retained_authorities')
        db.execute('INSERT INTO pki_retained_authorities VALUES (?,?,?,?,?)', (active_fingerprint, *active))
        description = json.loads(public_data)
        description.update(root=describe(root), issuer=describe(issuer))
        db.execute('UPDATE pki_authority SET issuer_cert=?,issuer_key=?,public_data=?,crl=?,crl_number=? WHERE id=1',
                   (incoming[1], encrypted, json.dumps(description), incoming[2], incoming[3]))
        db.execute('UPDATE device_signer SET issuer_sha256=?,key_sealed=? WHERE id=1', (target_fingerprint, sealed))
        audit(db, 'pki_same_root_issuer_transition', target_fingerprint)
    return {'active_issuer_sha256': target_fingerprint, 'retained_issuer_sha256': active_fingerprint,
            'active_issuer_crl': incoming[3], 'retained_issuer_crl': active[3],
            'rollback_manifest_sha256': rollback_sha}


def refresh_retained(state, source, expected_manifest, password, *, now=None):
    now = instant(now)
    password = password_bytes(password)
    bundle, encrypted, expected_active = load_bundle(source, expected_manifest)
    with RootCRLService(state).connect(write=True) as db:
        (active_fingerprint, active), *retained = authority_rows(db)
        if active_fingerprint != expected_active or len(retained) != 1:
            raise PKIError('EXPECTED_RETAINED_ISSUER_REQUIRED')
        previous_fingerprint, material = retained[0]
        if bundle[:2] != material[:2] or active[0] != material[0]:
            raise PKIError('EXPECTED_RETAINED_ISSUER_REQUIRED')
        validated_lists(db, active, now)
        _, issuer, _, old_list = validated_lists(db, material, now, expired_ok=True)
        key = load_key(encrypted, issuer, password)
        crl, number = sign_next(db, issuer, key, old_list, now)
        validated_lists(db, (*material[:2], crl, number), now)
        db.execute('UPDATE pki_retained_authorities SET crl=?,crl_number=? WHERE issuer_sha256=?',
                   (crl, number, previous_fingerprint))
        audit(db, 'pki_retained_issuer_crl_refreshed', previous_fingerprint)
    return {'retained_issuer_sha256': previous_fingerprint, 'retained_issuer_crl': number}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--source', required=True)
    parser.add_argument('--source-manifest-sha256', required=True)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument('--rollback-dir')
    operation.add_argument('--refresh-retained', action='store_true')
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error('Use the authorized CA operator console')
    if not re.fullmatch('[0-9a-f]{64}', args.source_manifest_sha256):
        parser.error('Exact issuer manifest digest required')
    password = getpass.getpass('AuthWire CA passphrase: ').encode()
    try:
        if args.refresh_retained:
            result = refresh_retained(args.state_dir, args.source, args.source_manifest_sha256, password)
        else:
            result = transition(args.state_dir, args.source, args.source_manifest_sha256, args.rollback_dir, password)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, 'CA transition refused: ' + type(error).__name__ + '\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
