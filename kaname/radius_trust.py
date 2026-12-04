"""Retention and validation of a current public CA chain for RADIUS rollover."""
import argparse
import json
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from .pki import PKIError, instant
from .root_crl import RootCRLService, authority, stored, validate_crl


TABLE = 'pki_retained_authorities'
MATERIAL_COLUMNS = 'root_cert,issuer_cert,crl,crl_number'


def authority_rows(db):
    """Return active then retained public material from the caller's snapshot."""
    current = db.execute(f'SELECT {MATERIAL_COLUMNS} FROM pki_authority WHERE id=1').fetchone()
    if current is None:
        raise PKIError('AUTHORITY_MISSING')
    fingerprint = x509.load_pem_x509_certificate(current[1]).fingerprint(hashes.SHA256()).hex()
    rows = [(fingerprint, current)]
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
        previous = db.execute(f'''SELECT issuer_sha256,{MATERIAL_COLUMNS}
            FROM pki_retained_authorities WHERE issuer_sha256<>? LIMIT 2''', (fingerprint,)).fetchall()
        if len(previous) > 1:
            raise PKIError('MULTIPLE_RETAINED_AUTHORITIES')
        rows.extend((key, tuple(material)) for key, *material in previous)
    return rows


def validated_lists(db, material, now, *, expired_ok=False, publish_revocations=False):
    root_pem, issuer_pem, crl_pem, crl_number = material
    root, issuer = authority(root_pem, issuer_pem, now)
    if not issuer.not_valid_before_utc <= now < issuer.not_valid_after_utc:
        raise PKIError('ISSUER_NOT_CURRENT')
    root_list = stored(db, root, now, expired_ok=expired_ok)
    if root_list is None:
        raise PKIError('ROOT_CRL_MISSING')
    if not publish_revocations and root_list[0].get_revoked_certificate_by_serial_number(issuer.serial_number) is not None:
        raise PKIError('ISSUER_REVOKED_BY_ROOT')
    issuer_list = validate_crl(crl_pem, issuer, now, expired_ok=expired_ok)
    if type(crl_number) is not int or issuer_list[1] != crl_number:
        raise PKIError('ISSUER_CRL_LEDGER_MISMATCH')
    return root, issuer, root_list, issuer_list


def checked_authority(db, material, now):
    _, issuer, _, (issuer_list, _) = validated_lists(db, material, now)
    return issuer, issuer_list


def advances_crl(current, previous):
    """Compare validated (CRL, number) pairs for the same signer."""
    crl, number = current
    old, old_number = previous
    if crl.fingerprint(hashes.SHA256()) == old.fingerprint(hashes.SHA256()):
        return False
    entries = {entry.serial_number: (entry.revocation_date_utc, list(entry.extensions)) for entry in crl}
    if (number <= old_number or crl.last_update_utc < old.last_update_utc
            or crl.next_update_utc < old.next_update_utc
            or any(entries.get(entry.serial_number) != (entry.revocation_date_utc, list(entry.extensions)) for entry in old)):
        raise PKIError('CRL_ROLLBACK_OR_REMOVED_REVOCATION')
    return True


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


def import_retained_crls(state, expected_issuer_sha256, *, root_crl=None, issuer_crl=None, now=None):
    """Accept fresh externally signed lists for the already retained chain."""
    if root_crl is None and issuer_crl is None:
        raise PKIError('SIGNED_CRL_REQUIRED')
    now = instant(now)
    with RootCRLService(state).connect(write=True) as db:
        previous = authority_rows(db)[1:]
        if not previous or previous[0][0] != expected_issuer_sha256:
            raise PKIError('RETAINED_ISSUER_IDENTITY_MISMATCH')
        root, issuer, old_root, old_issuer = validated_lists(
            db, previous[0][1], now, expired_ok=True, publish_revocations=True)
        changed = []
        if root_crl is not None:
            candidate = validate_crl(root_crl, root, now)
            if advances_crl(candidate, old_root):
                db.execute('UPDATE pki_root_crls SET crl=?,number=? WHERE root_sha256=?',
                           (root_crl, candidate[1], root.fingerprint(hashes.SHA256()).hex()))
                changed.append('root')
        if issuer_crl is not None:
            candidate = validate_crl(issuer_crl, issuer, now)
            if advances_crl(candidate, old_issuer):
                db.execute('UPDATE pki_retained_authorities SET crl=?,crl_number=? WHERE issuer_sha256=?',
                           (issuer_crl, candidate[1], expected_issuer_sha256))
                changed.append('issuer')
        if changed:
            revision = db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0]
            db.execute('INSERT INTO audit(event,revision) VALUES (?,?)',
                       (f'radius_retained_crls_imported:{expected_issuer_sha256}:{",".join(changed)}', revision))
    return {'issuer_sha256': expected_issuer_sha256, 'updated': changed}


def read_crl(path):
    if path is None:
        return None
    with Path(path).open('rb') as source:
        return source.read(4 * 1024 * 1024 + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--retain-current-issuer-sha256')
    action.add_argument('--retained-issuer-sha256')
    parser.add_argument('--root-crl')
    parser.add_argument('--issuer-crl')
    args = parser.parse_args()
    try:
        if args.retain_current_issuer_sha256:
            if args.root_crl or args.issuer_crl:
                parser.error('CRL input requires --retained-issuer-sha256')
            result = retain_current_authority(args.state_dir, args.retain_current_issuer_sha256)
        else:
            result = import_retained_crls(args.state_dir, args.retained_issuer_sha256,
                                          root_crl=read_crl(args.root_crl), issuer_crl=read_crl(args.issuer_crl))
    except (ValueError, OSError) as error:
        parser.exit(1, f'Unable to retain the current authority: {error}\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
