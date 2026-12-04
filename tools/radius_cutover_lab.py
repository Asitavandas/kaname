"""Rehearse CA activation and rollback with disposable state and loopback RADIUS."""
import argparse
import json
from pathlib import Path
import secrets
import socket
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from kaname.pki import PKIService
from kaname.radius_trust import authority_rows, import_retained_crls
from tests.test_radius_overlap import rollover_fixture, sha256, signed_crl, switch_fixture_authority
from tools.radius_lab import FQDN, private_file
from tools.radius_overlap_lab import check_case, daemon, prepare_directory_fixture, prepare_runtime


PEM = serialization.Encoding.PEM
ALLOW = {'expected': 2, 'reason': 'POLICY_ALLOW'}


def issue_server(state, password, issuer):
    key = serialization.load_pem_private_key((state / 'radius/server-key.pem').read_bytes(), None)
    csr = (x509.CertificateSigningRequestBuilder().subject_name(x509.Name([]))
           .add_extension(x509.SubjectAlternativeName([x509.DNSName(FQDN)]), critical=False)
           .sign(key, hashes.SHA256()))
    pem = PKIService(state).issue_radius(csr.public_bytes(PEM), password)
    cert = x509.load_pem_x509_certificate(pem)
    cert.verify_directly_issued_by(issuer)
    return pem, format(cert.serial_number, 'x')


def check_server(runtime, issuer):
    leaf, chain = x509.load_pem_x509_certificates((runtime / 'certs/server.pem').read_bytes())
    leaf.verify_directly_issued_by(issuer)
    if sha256(chain) != sha256(issuer):
        raise AssertionError('Unexpected served issuer during the CA transition')


def run_lab(prefix):
    secret = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix='authwire-ca-cutover-') as tmp:
        root = Path(tmp)
        private_file(root / 'LAB_ONLY', 'KANAME temporary loopback EAP-TLS laboratory\n')
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        m = rollover_fixture(root, secret, auth_port=port, promote=False)
        state = root / 'state'
        path = state / 'radius/server.pem'
        original = path.read_bytes()
        dual = 'both-roots.pem'
        private_file(root / 'certs' / dual, m.active[0] + m.successor[0])
        fixture = prepare_directory_fixture(root)
        facts = []

        before = root / 'before'
        prepare_runtime(root, prefix, before)
        check_server(before, m.old_issuer)
        with daemon(before, prefix, port, secret) as relay:
            facts.append(check_case(root, relay, secret, fixture, 'before-old-client', 'computer', m.old, **ALLOW))

        switch_fixture_authority(root, m.new_authority)
        successor_pem, successor_serial = issue_server(state, m.password, m.new_issuer)
        path.write_bytes(successor_pem)
        switched = root / 'switched'
        prepare_runtime(root, prefix, switched)
        check_server(switched, m.new_issuer)
        with daemon(switched, prefix, port, secret) as relay:
            facts.append(check_case(root, relay, secret, fixture, 'switched-old-trust-only-refused',
                                    'computer', m.old, expected=3))
            facts.append(check_case(root, relay, secret, fixture, 'switched-old-client', 'computer', m.old,
                                    ca=dual, **ALLOW))
            facts.append(check_case(root, relay, secret, fixture, 'switched-new-client', 'successor', m.new,
                                    ca=dual, **ALLOW))

        # This signed change arrives after the cutover. Restoring a database
        # snapshot or stale former-issuer CRL would discard it.
        withdrawn = x509.load_pem_x509_certificate((root / 'certs/unbound.pem').read_bytes())
        next_number = m.active[3] + 1
        revised = signed_crl(m.old_issuer, m.old_issuer_key, m.now, revoked=withdrawn.serial_number,
                             number=next_number, entries=x509.load_pem_x509_crl(m.active[2]))
        import_retained_crls(state, sha256(m.old_issuer), issuer_crl=revised)
        switch_fixture_authority(root, m.old_authority)
        path.write_bytes(original)
        _, restored_serial = issue_server(state, m.password, m.old_issuer)
        with m.store.connect() as db:
            rows = authority_rows(db)
            if [fingerprint for fingerprint, _ in rows] != [sha256(m.old_issuer), sha256(m.new_issuer)]:
                raise AssertionError('Rollback lost an authorized trust chain')
            if rows[0][1][2:] != (revised, next_number):
                raise AssertionError('Rollback lost the newer CRL')
            for serial in (successor_serial, restored_serial):
                if not db.execute('SELECT 1 FROM pki_certificates WHERE serial=?', (serial,)).fetchone():
                    raise AssertionError('Rollback lost an issuance record')
        refreshed = x509.load_pem_x509_crl(PKIService(state).refresh_crl(m.password))
        if refreshed.get_revoked_certificate_by_serial_number(withdrawn.serial_number) is None:
            raise AssertionError('The first refresh after rollback lost the retained revocation')
        restored = root / 'restored'
        prepare_runtime(root, prefix, restored)
        check_server(restored, m.old_issuer)
        with daemon(restored, prefix, port, secret) as relay:
            facts.append(check_case(root, relay, secret, fixture, 'restored-old-client', 'computer', m.old, **ALLOW))
            facts.append(check_case(root, relay, secret, fixture, 'restored-new-client', 'successor', m.new,
                                    ca=dual, **ALLOW))
            facts.append(check_case(root, relay, secret, fixture, 'restored-revocation-preserved', 'unbound',
                                    withdrawn, ca=dual, expected=3))
    return {'cases': facts, 'retained_latest_crl': True, 'retained_issuance_records': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--radius-prefix', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_lab(args.radius_prefix.resolve()), indent=2))


if __name__ == '__main__':
    main()
