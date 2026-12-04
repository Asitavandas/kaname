"""Exercise both CA generations through the generated FreeRADIUS runtime."""
import argparse
from contextlib import contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile

from cryptography import x509

from kaname.radius_trust import import_retained_crls
from tests.test_radius import GUID, account
from tests.test_radius_overlap import rollover_fixture, sha256, signed_crl
from tools.radius_ca_files import crl_name
from tools.radius_crl_sync import sync
from tools.radius_lab import Relay, eap_case, private_file, wait_ready
from tools.radius_runtime import generate


@contextmanager
def daemon(runtime, prefix, port, secret):
    log = runtime / 'private-debug.log'
    with log.open('wb') as handle:
        process = subprocess.Popen([str(prefix / 'sbin/radiusd'), '-f', '-l', 'stdout', '-D',
                                    str(prefix / 'share/freeradius'), '-d', str(runtime)],
                                   stdout=handle, stderr=subprocess.STDOUT)
        relay = None
        try:
            wait_ready(process, log)
            relay = Relay(port, secret)
            yield relay
        finally:
            if relay:
                relay.close()
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def prepare_runtime(root, prefix, runtime):
    runtime.mkdir(mode=0o700)
    generate(runtime, prefix, root / 'state')
    module = runtime / 'mods-enabled/python3'
    config = module.read_text().replace('module = kaname.radius_adapter', 'module = overlap_fixture')
    # Only the directory service is synthetic. Keep generated TLS, trust,
    # source-address validation and NAS settings in the real runtime.
    prefix_path = ' python_path = "'
    config = config.replace(prefix_path, prefix_path + str(root) + ':', 1)
    module.write_text(config)


def prepare_directory_fixture(root):
    private_file(root / 'overlap_fixture.py',
                 'from tests.radius_fixture import authorize as checked\n'
                 'def authorize(pairs):\n    return checked(pairs, ' + repr(str(root)) + ')\n')
    holder = asdict(account())
    holder['security_group_sids'] = sorted(holder['security_group_sids'])
    private_file(root / 'fixture.json', '{}')
    return {'lab_only': True, 'nas_ip': '127.0.0.1', 'use_production_adapter': True,
            'directory_available': True, 'accounts': {GUID: holder}}


def check_case(root, relay, secret, data, label, name, cert, *, expected, reason=None, ca='root-ca.pem'):
    data.update(case=label, expected_certificate_sha256=sha256(cert))
    (root / 'fixture.json').write_text(json.dumps(data))
    fact = eap_case(root, relay, secret, label, name, expected=expected, reason=reason, ca=ca)
    events = [json.loads(line) for line in (root / 'decisions.jsonl').read_text().splitlines()]
    matches = [event for event in events if event['case'] == label]
    if reason:
        if len(matches) != 1 or matches[0]['certificate_sha256_verified'] is not True:
            raise AssertionError(label + ': expected native client certificate fingerprint')
    elif matches:
        raise AssertionError(label + ': native TLS reject entered certificate authorization')
    return fact


def run_lab(prefix):
    secret = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix='authwire-ca-overlap-') as tmp:
        root = Path(tmp)
        private_file(root / 'LAB_ONLY', 'KANAME temporary loopback EAP-TLS laboratory\n')
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        material = rollover_fixture(root, secret, auth_port=port)
        runtime = root / 'runtime'
        prepare_runtime(root, prefix, runtime)
        ca = runtime / 'ca'
        for name, expected in zip(('root-ca.pem', 'issuer-ca.pem', 'issuer-crl.pem'), material.successor[:3]):
            if (ca / name).read_bytes() != expected:
                raise AssertionError('The appliance dashboard paths should expose the active CA')
        data = prepare_directory_fixture(root)
        facts = []

        def case(relay, label, name, cert, *, expected, reason=None):
            facts.append(check_case(root, relay, secret, data, label, name, cert, expected=expected, reason=reason))

        with daemon(runtime, prefix, port, secret) as relay:
            case(relay, 'retained-ca-client', 'computer', material.old, expected=2, reason='POLICY_ALLOW')
            case(relay, 'active-ca-client', 'successor', material.new, expected=2, reason='POLICY_ALLOW')
            revoked = signed_crl(material.old_issuer, material.old_issuer_key, material.now,
                                 revoked=material.old.serial_number, number=material.active[3] + 1,
                                 entries=x509.load_pem_x509_crl(material.active[2]))
            import_retained_crls(root / 'state', sha256(material.old_issuer), issuer_crl=revoked)
            result = sync(root / 'state', ca)
            published = ca / crl_name(material.old_issuer)
            if result['updated_crls'] != 1 or published.read_bytes() != revoked:
                raise AssertionError('The runtime timer did not publish the retained issuer CRL')
        # A fresh disposable process proves native CRL enforcement separately
        # from the registry. The normal lab also covers real hot-cache reload.
        with daemon(runtime, prefix, port, secret) as relay:
            case(relay, 'retained-ca-native-revoked', 'computer', material.old, expected=3)
            case(relay, 'active-ca-still-valid', 'successor', material.new, expected=2, reason='POLICY_ALLOW')
    return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--radius-prefix', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_lab(args.radius_prefix.resolve()), indent=2))


if __name__ == '__main__':
    main()
