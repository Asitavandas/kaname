"""Prove the same-root issuer switch, retained CRL, and rollback on loopback."""

import argparse
import json
from pathlib import Path
import secrets
import socket
import tempfile

from kaname.device_enrollment import DeviceEnrollment
from kaname.operations import Operations
from tests.test_radius_overlap import rollover_fixture, sha256
from tools.radius_cutover_lab import ALLOW, check_server, issue_server
from tools.radius_lab import private_file
from tools.radius_overlap_lab import check_case, daemon, prepare_directory_fixture, prepare_runtime
from tools.radius_same_root_transition import refresh_retained, transition, write_rollback


def run_lab(radius_prefix):
    secret = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix='authwire-same-root-') as temporary:
        root = Path(temporary)
        private_file(root / 'LAB_ONLY', 'KANAME temporary loopback EAP-TLS laboratory\n')
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        fixture = rollover_fixture(root, secret, auth_port=port, promote=False, same_root=True)
        state = root / 'state'
        signer = DeviceEnrollment(Operations(fixture.store))
        signer.unlock_signer(fixture.password, 'loopback-fixture')
        candidate = root / 'candidate'
        candidate_sha = write_rollback(candidate, fixture.successor, fixture.new_authority[2],
                                       fixture.old_root, fixture.new_issuer, sha256(fixture.old_issuer))
        old_backup = root / 'original-issuer'
        first = transition(state, candidate, candidate_sha, old_backup, fixture.password)
        data = prepare_directory_fixture(root)
        facts = []

        def acceptance(path, served_by, label, *, old_expected=ALLOW):
            prepare_runtime(root, radius_prefix, path)
            check_server(path, served_by)
            with daemon(path, radius_prefix, port, secret) as relay:
                facts.extend((check_case(root, relay, secret, data, label+'-old', 'computer', fixture.old,
                                         **old_expected),
                              check_case(root, relay, secret, data, label+'-new', 'successor', fixture.new, **ALLOW)))

        # Keep the original server leaf while adding the successor client CA.
        server_file = state / 'radius/server.pem'
        original = server_file.read_bytes()
        acceptance(root / 'client-overlap', fixture.old_issuer, 'client-overlap')
        # One unchanged root pin still validates both generations of server leaf.
        successor_leaf, _ = issue_server(state, fixture.password, fixture.new_issuer)
        server_file.write_bytes(successor_leaf)
        acceptance(root / 'server-cutover', fixture.new_issuer, 'server-cutover')
        serial = format(fixture.old.serial_number, 'x')
        with fixture.store.connect() as db:
            db.execute("UPDATE pki_certificates SET revoked_at=?,reason='superseded' WHERE serial=?",
                       (fixture.now.isoformat(), serial))
        refresh_retained(state, old_backup, first['rollback_manifest_sha256'], fixture.password)
        transition(state, old_backup, first['rollback_manifest_sha256'], root / 'successor-rollback', fixture.password)
        server_file.write_bytes(original)
        acceptance(root / 'restored', fixture.old_issuer, 'restored', old_expected={'expected': 3})
        return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--radius-prefix', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_lab(args.radius_prefix.resolve()), indent=2))


if __name__ == '__main__':
    main()
