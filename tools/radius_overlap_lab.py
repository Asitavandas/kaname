"""Run native loopback EAP-TLS against the two enrolled CA generations."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile

from tests.test_radius import GUID, account
from tests.test_radius_overlap import rollover_fixture, sha256, signed_crl
from tools.radius_lab import Relay, configuration, eap_case, private_file, wait_ready


def run_lab(prefix):
    binary = prefix / 'sbin/radiusd'
    secret = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix='authwire-ca-overlap-') as tmp:
        root = Path(tmp)
        private_file(root / 'LAB_ONLY', 'KANAME temporary loopback EAP-TLS laboratory\n')
        material = rollover_fixture(root, secret)
        for name, value in {
            'old-root-crl.pem': material.old_root_crl,
            'new-root-ca.pem': material.successor[0],
            'new-issuer-ca.pem': material.successor[1],
            'new-root-crl.pem': material.new_root_crl,
            'new-issuer-crl.pem': material.successor[2],
        }.items():
            private_file(root / 'ca' / name, value)
        subprocess.run(['openssl', 'rehash', str(root / 'ca')], check=True, capture_output=True, timeout=10)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        configuration(root, prefix, port, secret, production_adapter=True)
        holder = asdict(account())
        holder['security_group_sids'] = sorted(holder['security_group_sids'])
        data = {'lab_only': True, 'nas_ip': '127.0.0.1', 'use_production_adapter': True,
                'directory_available': True, 'accounts': {GUID: holder}}
        fixture = root / 'fixture.json'
        private_file(fixture, '{}')
        log = root / 'private-debug.log'
        facts = []
        with log.open('wb') as handle:
            process = subprocess.Popen([str(binary), '-f', '-l', 'stdout', '-D',
                                        str(prefix / 'share/freeradius'), '-d', str(root)],
                                       stdout=handle, stderr=subprocess.STDOUT)
            relay = None
            try:
                wait_ready(process, log)
                relay = Relay(port, secret)

                def case(label, name, cert, *, expected, reason):
                    data.update(case=label, expected_certificate_sha256=sha256(cert))
                    fixture.write_text(json.dumps(data))
                    fact = eap_case(root, relay, secret, label, name, expected=expected, reason=reason)
                    events = [json.loads(line) for line in (root / 'decisions.jsonl').read_text().splitlines()]
                    matches = [event for event in events if event['case'] == label]
                    if len(matches) != 1 or matches[0]['certificate_sha256_verified'] is not True:
                        raise AssertionError(label + ': expected native client certificate fingerprint')
                    facts.append(fact)

                case('retained-ca-client', 'computer', material.old, expected=2, reason='POLICY_ALLOW')
                case('active-ca-client', 'successor', material.new, expected=2, reason='POLICY_ALLOW')
                # The native cache still has the original signed CRL. Verify
                # that the policy registry sees the newer signed ledger state.
                revoked = signed_crl(material.old_issuer, material.old_issuer_key, material.now,
                                     revoked=material.old.serial_number, number=2)
                with material.store.connect() as db:
                    db.execute('UPDATE pki_retained_authorities SET crl=?,crl_number=2', (revoked,))
                case('retained-ca-revoked', 'computer', material.old, expected=3, reason='CERTIFICATE_UNBOUND')
                case('active-ca-still-valid', 'successor', material.new, expected=2, reason='POLICY_ALLOW')
            finally:
                if relay:
                    relay.close()
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
    return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--radius-prefix', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_lab(args.radius_prefix.resolve()), indent=2))


if __name__ == '__main__':
    main()
