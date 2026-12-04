"""Prepare an encrypted AuthWire issuer candidate under the existing root."""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from kaname.pki import PKIError, PKIService, describe, instant, make_ca, password_bytes, private_pem, public_der, write_new
from kaname.radius_trust import MATERIAL_COLUMNS, validated_lists
from kaname.root_crl import RootCRLService, validate_crl


PEM = serialization.Encoding.PEM


def stage_issuer(state, output, expected_issuer_sha256, password, *, now=None):
    """Write a candidate to a new private directory. The live database is read-only."""
    if os.name != 'posix':
        raise PKIError('POSIX_CANDIDATE_HOST_REQUIRED')
    password_bytes(password)
    now = instant(now)
    output = Path(output).absolute()
    parent = output.parent
    if (any(p.is_symlink() for p in (parent, *parent.parents)) or not parent.is_dir()
            or parent.stat().st_uid != os.geteuid() or parent.stat().st_mode & 0o077):
        raise PKIError('PRIVATE_CANDIDATE_PARENT_REQUIRED')

    with RootCRLService(state).connect() as db:
        current = db.execute(f'SELECT {MATERIAL_COLUMNS}, root_key FROM pki_authority WHERE id=1').fetchone()
        if not current:
            raise PKIError('AUTHORITY_MISSING')
        root, current_issuer, _, _ = validated_lists(db, current[:4], now)
        predecessor = describe(current_issuer)['fingerprint_sha256']
        if expected_issuer_sha256 != predecessor:
            raise PKIError('ISSUER_IDENTITY_MISMATCH')
        root_key = serialization.load_pem_private_key(current[4], password)
        if not isinstance(root_key, rsa.RSAPrivateKey) or public_der(root_key.public_key()) != public_der(root.public_key()):
            raise PKIError('ROOT_KEY_MISMATCH')

    new_key = rsa.generate_private_key(65537, 3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'AuthWire Issuer ' + uuid.uuid4().hex[:8])])
    issuer = make_ca(name, new_key, root, root_key, now, 1095, 0)
    crl = PKIService._build_crl(issuer, new_key, [], 1, now).public_bytes(PEM)
    validate_crl(crl, issuer, now)
    files = {'root-ca.pem': root.public_bytes(PEM), 'issuer-ca.pem': issuer.public_bytes(PEM),
             'issuer-crl.pem': crl, 'issuer-key.encrypted.pem': private_pem(new_key, password)}
    metadata = {'version': 1, 'root': describe(root), 'issuer': describe(issuer),
                'predecessor_issuer_sha256': predecessor, 'issuer_crl_number': 1,
                'sha256': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}

    output.mkdir(mode=0o700)
    try:
        for name, data in files.items():
            write_new(output / name, data)
        write_new(output / 'manifest.json', (json.dumps(metadata, sort_keys=True) + '\n').encode())
    except BaseException:
        shutil.rmtree(output)
        raise
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--expected-current-issuer-sha256', required=True)
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error('Run from the authorized CA operator console')
    password = getpass.getpass('AuthWire CA passphrase: ').encode()
    try:
        result = stage_issuer(args.state_dir, args.output, args.expected_current_issuer_sha256, password)
    except (ValueError, OSError) as error:
        parser.exit(1, 'Issuer staging failed: ' + type(error).__name__ + '\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
