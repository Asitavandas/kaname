"""Retention and validation of a current public CA chain for RADIUS rollover."""
import argparse
import json

from cryptography.hazmat.primitives import hashes

from .pki import PKIError, instant
from .root_crl import RootCRLService, authority, stored, validate_crl


TABLE = 'pki_retained_authorities'


def checked_authority(db, material, now):
    root_pem, issuer_pem, crl_pem, crl_number = material
    root, issuer = authority(root_pem, issuer_pem, now)
    if not issuer.not_valid_before_utc <= now < issuer.not_valid_after_utc:
        raise PKIError('ISSUER_NOT_CURRENT')
    root_list = stored(db, root, now)
    if root_list is None:
        raise PKIError('ROOT_CRL_MISSING')
    if root_list[0].get_revoked_certificate_by_serial_number(issuer.serial_number) is not None:
        raise PKIError('ISSUER_REVOKED_BY_ROOT')
    issuer_list, number = validate_crl(crl_pem, issuer, now)
    if type(crl_number) is not int or number != crl_number:
        raise PKIError('ISSUER_CRL_LEDGER_MISMATCH')
    return issuer, issuer_list


def retain_current_authority(state, expected_issuer_sha256, *, now=None):
    """Stage only the configured chain. It remains active after this operation."""
    now = instant(now)
    with RootCRLService(state).connect(write=True) as db:
        material = db.execute('SELECT root_cert,issuer_cert,crl,crl_number FROM pki_authority WHERE id=1').fetchone()
        if material is None:
            raise PKIError('AUTHORITY_MISSING')
        issuer, issuer_list = checked_authority(db, material, now)
        fingerprint = issuer.fingerprint(hashes.SHA256()).hex()
        if expected_issuer_sha256 != fingerprint:
            raise PKIError('ISSUER_IDENTITY_MISMATCH')
        db.execute('''CREATE TABLE IF NOT EXISTS pki_retained_authorities (
            issuer_sha256 TEXT PRIMARY KEY, root_cert BLOB NOT NULL, issuer_cert BLOB NOT NULL,
            crl BLOB NOT NULL, crl_number INTEGER NOT NULL CHECK(crl_number>0))''')
        previous = db.execute('SELECT issuer_sha256,crl,crl_number FROM pki_retained_authorities').fetchone()
        if previous is not None:
            previous_issuer, previous_crl, previous_number = previous
            if previous_issuer != fingerprint:
                raise PKIError('PREVIOUS_AUTHORITY_STILL_RETAINED')
            if material[3] < previous_number or (material[3] == previous_number and material[2] != previous_crl):
                raise PKIError('ISSUER_CRL_WOULD_REGRESS')
        if previous is None or previous_number != material[3]:
            db.execute('''INSERT INTO pki_retained_authorities VALUES (?,?,?,?,?)
                ON CONFLICT(issuer_sha256) DO UPDATE SET crl=excluded.crl,crl_number=excluded.crl_number''',
                (fingerprint, *material))
            revision = db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0]
            db.execute('INSERT INTO audit(event,revision) VALUES (?,?)',
                       (f'radius_authority_retained:{fingerprint}:{material[3]}', revision))
    return {'issuer_sha256': fingerprint, 'issuer_crl_number': material[3],
            'issuer_crl_next_update': issuer_list.next_update_utc.isoformat()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--retain-current-issuer-sha256', required=True)
    args = parser.parse_args()
    try:
        result = retain_current_authority(args.state_dir, args.retain_current_issuer_sha256)
    except (ValueError, OSError) as error:
        parser.exit(1, f'Unable to retain the current authority: {error}\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
