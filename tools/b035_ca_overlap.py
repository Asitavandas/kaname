"""Exercise issuer and root rollover against a disposable AuthWire database."""
from base64 import b64decode
from datetime import timedelta
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from kaname.crl_distribution import public_crls
from kaname.operations import Operations
from kaname.pki import PKIService, instant, make_ca
from kaname.radius_adapter import decision_for_pairs
from tests.test_radius import DOMAIN, account, policy
from tools.radius_lab import leaf

PEM = serialization.Encoding.PEM


def subject(label):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])


def fingerprint(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def crl(cert, key, now):
    return (x509.CertificateRevocationListBuilder().issuer_name(cert.subject)
            .last_update(now).next_update(now + timedelta(days=1))
            .add_extension(x509.CRLNumber(1), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))


def make_fixture(root_path):
    now = instant()
    pki = PKIService(root_path)
    pki.store.save(0, config={'appliance_fqdn': 'radius.lab.example.test', 'ad_domain': DOMAIN,
                              'dc_ips': ['127.0.0.1'], 'radius_clients': [], 'access_modes': ['wired']})
    password = secrets.token_hex(24).encode()
    pki.initialize(password, now=now)
    ops = Operations(pki.store)
    network = ops.save_network(pki.store.snapshot()['revision'], {
        'vlans': [{'id': 33, 'name': 'Test', 'description': ''}],
        'radius_clients': [{'name': 'Loopback', 'ip': '127.0.0.1', 'secret': secrets.token_hex(32),
                            'access_type': 'wired'}],
        'authentication_port': 18120, 'accounting_port': 18130,
    })
    with pki.store.connect() as db:
        root_pem, issuer_pem, root_key_pem, issuer_key_pem = db.execute(
            'SELECT root_cert,issuer_cert,root_key,issuer_key FROM pki_authority WHERE id=1').fetchone()
        db.execute('UPDATE state SET revision=?,policies=? WHERE id=1',
                   (network['revision']+1, json.dumps([policy()])))
        db.execute('''CREATE TABLE radius_certificate_bindings(
            issuer_sha256 TEXT, serial TEXT, domain TEXT, object_guid TEXT, sid TEXT,
            kind TEXT, active INTEGER, PRIMARY KEY(issuer_sha256, serial))''')
        db.execute('CREATE TABLE pki_root_crls(root_sha256 TEXT PRIMARY KEY, crl BLOB, number INTEGER)')
    root_a, issuer_a = (x509.load_pem_x509_certificate(data) for data in (root_pem, issuer_pem))
    root_key_a, issuer_key_a = (serialization.load_pem_private_key(data,password)
                                for data in (root_key_pem, issuer_key_pem))
    key_b = rsa.generate_private_key(65537, 3072)
    issuer_b = make_ca(subject('Pilot renewed issuer'), key_b, root_a, root_key_a, now, 100, 0)
    root_key_c = rsa.generate_private_key(65537, 3072)
    root_c = make_ca(subject('Pilot new root'), root_key_c, None, root_key_c, now, 200, 1)
    key_c = rsa.generate_private_key(65537, 3072)
    issuer_c = make_ca(subject('Pilot new root issuer'), key_c, root_c, root_key_c, now, 100, 0)
    same_key = make_ca(issuer_a.subject, issuer_key_a, root_a, root_key_a, now, 100, 0)
    chains = {
        'original': (root_a, issuer_a, crl(root_a,root_key_a,now), crl(issuer_a,issuer_key_a,now)),
        'issuer_rekey': (root_a, issuer_b, crl(root_a,root_key_a,now), crl(issuer_b,key_b,now)),
        'root_rekey': (root_c, issuer_c, crl(root_c,root_key_c,now), crl(issuer_c,key_c,now)),
        'issuer_same_key': (root_a, same_key, crl(root_a,root_key_a,now), crl(same_key,issuer_key_a,now)),
    }
    client_key = rsa.generate_private_key(65537, 2048)
    clients = {
        'old_client': (issuer_a, leaf(client_key,issuer_a,issuer_key_a,'Original client')),
        'new_issuer_client': (issuer_b, leaf(client_key,issuer_b,key_b,'New issuer client')),
        'new_root_client': (issuer_c, leaf(client_key,issuer_c,key_c,'New root client')),
    }
    directory_account = account()
    with pki.store.connect() as db:
        for root, _, root_list, _ in chains.values():
            db.execute('INSERT OR IGNORE INTO pki_root_crls VALUES (?,?,1)',
                       (fingerprint(root), root_list.public_bytes(PEM)))
        for issuer, cert in clients.values():
            serial = format(cert.serial_number, 'x')
            db.execute('INSERT INTO pki_certificates(serial,certificate) VALUES (?,?)',
                       (serial, cert.public_bytes(PEM)))
            db.execute('INSERT INTO radius_certificate_bindings VALUES (?,?,?,?,?,?,1)',
                       (fingerprint(issuer), serial, directory_account.domain, directory_account.object_guid,
                        directory_account.sid, directory_account.kind))
    return pki, chains, clients, directory_account


def main():
    with tempfile.TemporaryDirectory(prefix='authwire-ca-rollover-') as tmp:
        root_dir = Path(tmp)
        pki, chains, clients, directory_account = make_fixture(root_dir)
        chosen = ('original', 'issuer_rekey', 'root_rekey')
        roots = [chains[key][0] for key in ('original', 'root_rekey')]
        issuers = [chains[key][1] for key in chosen]
        lists = [chains[key][2] for key in ('original', 'root_rekey')] + [chains[key][3] for key in chosen]
        for path, values in (('roots.pem', roots),('issuers.pem', issuers),('crls.pem', lists)):
            (root_dir/path).write_bytes(b''.join(value.public_bytes(PEM) for value in values))
        openssl_pass = {}
        for name, (_, cert) in clients.items():
            (root_dir/'validate.pem').write_bytes(cert.public_bytes(PEM))
            run = subprocess.run(['openssl','verify','-purpose','sslclient','-crl_check_all',
                '-CAfile',str(root_dir/'roots.pem'),'-untrusted',str(root_dir/'issuers.pem'),
                '-CRLfile',str(root_dir/'crls.pem'),str(root_dir/'validate.pem')], capture_output=True, timeout=5)
            openssl_pass[name] = run.returncode == 0
        results = {}
        publications = {}
        for label in (*chosen, 'issuer_same_key', 'original_restored'):
            root, issuer, _, current_list = chains['original' if label == 'original_restored' else label]
            # Model an authority switch in this disposable fixture DB only.
            with pki.store.connect() as db:
                db.execute('UPDATE pki_authority SET root_cert=?,issuer_cert=?,crl=?,crl_number=1 WHERE id=1',
                           (root.public_bytes(PEM), issuer.public_bytes(PEM), current_list.public_bytes(PEM)))
            public = public_crls(root_dir)
            publications[label] = (public.keys() == {'version','root_crl','issuer_crl'} and
                                  x509.load_der_x509_crl(b64decode(public['issuer_crl'])).issuer == issuer.subject)
            results[label] = {}
            for name, (_, cert) in clients.items():
                pairs = [('Packet-Src-IP-Address','127.0.0.1'),
                         ('TLS-Client-Cert-Serial', format(cert.serial_number,'x'))]
                decision = decision_for_pairs(pairs,state=root_dir,
                    directory_factory=lambda _: SimpleNamespace(lookup=lambda domain,guid: directory_account))
                results[label][name] = decision.reason
        expected = {
            'original':'old_client','issuer_rekey':'new_issuer_client','root_rekey':'new_root_client',
            'issuer_same_key':None,'original_restored':'old_client',
        }
        assert all(openssl_pass.values()) and all(publications.values())
        for phase, outcome in results.items():
            assert [name for name, reason in outcome.items() if reason=='POLICY_ALLOW'] == (
                [expected[phase]] if expected[phase] else [])
            assert all(reason in {'POLICY_ALLOW','CERTIFICATE_UNBOUND'} for reason in outcome.values())
        print('B035_CA',json.dumps({'openssl_overlap':openssl_pass,'application':results,
                                  'one_current_crl_pair':publications}))


if __name__ == '__main__':
    main()
