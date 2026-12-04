"""The normal adapter verifies both generations against disposable CA state."""
from datetime import timedelta
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from kaname.operations import Operations
from kaname.pki import PKIError, PKIService, instant, make_ca
from kaname.radius_adapter import decision_for_pairs
from kaname.radius_trust import retain_current_authority
from kaname.root_crl import RootCRLService
from tests.test_radius import DOMAIN, GUID, SID, account, policy
from tools.radius_lab import leaf, material, private_file

PEM = serialization.Encoding.PEM


def sha256(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def name(value):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, value)])


def signed_crl(ca, key, now, *, revoked=None, number=1, entries=(), days=1):
    builder = (x509.CertificateRevocationListBuilder().issuer_name(ca.subject)
               .last_update(now).next_update(now + timedelta(days=days))
               .add_extension(x509.CRLNumber(number), False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False))
    for entry in entries:
        builder = builder.add_revoked_certificate(entry)
    if revoked is not None:
        builder = builder.add_revoked_certificate(x509.RevokedCertificateBuilder()
                .serial_number(revoked).revocation_date(now).build())
    return builder.sign(key, hashes.SHA256()).public_bytes(PEM)


def rollover_fixture(root, secret, *, auth_port=18120):
    """Prepare enrolled leaves for two independently rooted, test-only chains."""
    password = secrets.token_hex(24).encode()
    info = material(root, password=password)
    now = instant()
    pki = PKIService(root / 'state')
    store = pki.store
    revision = Operations(store).save_network(store.snapshot()['revision'], {
        'vlans': [{'id': 33, 'name': 'Test', 'description': ''}],
        'radius_clients': [{'name': 'Loopback', 'ip': '127.0.0.1', 'secret': secret, 'access_type': 'wired'}],
        'authentication_port': auth_port, 'accounting_port': 18130,
    })['revision']
    store.save(revision, policies=[policy()])
    with store.connect() as db:
        active = db.execute('SELECT root_cert,issuer_cert,crl,crl_number FROM pki_authority WHERE id=1').fetchone()
        old_root_key_pem, old_key_pem = db.execute('SELECT root_key,issuer_key FROM pki_authority WHERE id=1').fetchone()
        db.execute('''CREATE TABLE radius_certificate_bindings (
            issuer_sha256 TEXT,serial TEXT,domain TEXT,object_guid TEXT,sid TEXT,kind TEXT,
            active INTEGER,PRIMARY KEY(issuer_sha256,serial))''')
        db.execute('INSERT INTO radius_certificate_bindings VALUES (?,?,?,?,?,?,1)',
                   (info['issuer_sha256'], info['serials']['computer'], DOMAIN, GUID, SID, 'computer'))
    old_root, old_issuer = (x509.load_pem_x509_certificate(pem) for pem in active[:2])
    server = root / 'state/radius'
    server.mkdir(mode=0o700)
    private_file(server / 'server-key.pem', (root / 'certs/server-key.pem').read_bytes())
    server_cert = x509.load_pem_x509_certificate((root / 'certs/server.pem').read_bytes())
    private_file(server / 'server.pem', server_cert.public_bytes(PEM))
    old_root_crl = RootCRLService(root / 'state').refresh(password, sha256(old_root), initialize=True, now=now)
    retain_current_authority(root / 'state', sha256(old_issuer), now=now)
    old_leaf = x509.load_pem_x509_certificate((root / 'certs/computer.pem').read_bytes())

    root_key = rsa.generate_private_key(65537, 3072)
    new_root = make_ca(name('Successor root'), root_key, None, root_key, now, 90, 1)
    issuer_key = rsa.generate_private_key(65537, 3072)
    new_issuer = make_ca(name('Successor issuer'), issuer_key, new_root, root_key, now, 60, 0)
    client_key = rsa.generate_private_key(65537, 2048)
    new_leaf = leaf(client_key, new_issuer, issuer_key, 'Renewed computer')
    root_crl, issuer_crl = (signed_crl(ca, key, now) for ca, key in ((new_root, root_key), (new_issuer, issuer_key)))
    successor = (new_root.public_bytes(PEM), new_issuer.public_bytes(PEM), issuer_crl, 1)
    serial = format(new_leaf.serial_number, 'x')
    with store.connect() as db:
        db.execute('INSERT INTO pki_root_crls VALUES (?,?,1)', (sha256(new_root), root_crl))
        db.execute('INSERT INTO pki_certificates(serial,certificate) VALUES (?,?)', (serial, new_leaf.public_bytes(PEM)))
        db.execute('INSERT INTO radius_certificate_bindings VALUES (?,?,?,?,?,?,1)',
                   (sha256(new_issuer), serial, DOMAIN, GUID, SID, 'computer'))
        # This simulates the CA switch in disposable state. The test never changes live keys.
        db.execute('UPDATE pki_authority SET root_cert=?,issuer_cert=?,crl=?,crl_number=? WHERE id=1', successor)
    private_file(root / 'certs/successor.pem', new_leaf.public_bytes(PEM) + successor[1])
    private_file(root / 'certs/successor-key.pem', client_key.private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return SimpleNamespace(store=store, now=now, active=active, successor=successor, old=old_leaf, new=new_leaf,
                           old_root=old_root, old_root_crl=old_root_crl, old_issuer=old_issuer,
                           old_root_key=serialization.load_pem_private_key(old_root_key_pem, password),
                           old_issuer_key=serialization.load_pem_private_key(old_key_pem, password),
                           new_root=new_root, new_root_key=root_key, new_issuer=new_issuer, new_root_crl=root_crl)


class RolloverAuthorizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.fixture = rollover_fixture(Path(cls.temp.name), secrets.token_hex(32))

    def setUp(self):
        self.material = self.fixture
        # Isolate each test from mutations to the CA, CRL and binding ledgers.
        self.temp_copy = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_copy.cleanup)
        from kaname.store import Store
        self.store = Store(self.temp_copy.name)
        with self.material.store.connect() as source, self.store.connect() as dest:
            source.backup(dest)
        self.directory_calls = []

    def decision(self, cert, *, fingerprint=True, directory_change=None):
        def lookup(domain, guid):
            self.directory_calls.append((domain, guid))
            if directory_change:
                directory_change()
            return account()

        pairs = [('Packet-Src-IP-Address', '127.0.0.1'), ('TLS-Client-Cert-Serial', format(cert.serial_number, 'x'))]
        if fingerprint is not False:
            pairs.append(('TLS-Client-Cert-SHA256', sha256(cert) if fingerprint is True else fingerprint))
        return decision_for_pairs(pairs, state=Path(self.temp_copy.name),
                                  directory_factory=lambda _: SimpleNamespace(lookup=lookup))

    def test_both_enrolled_leaves_and_no_legacy_fallback_during_overlap(self):
        for client in (self.material.old, self.material.new):
            self.assertEqual('POLICY_ALLOW', self.decision(client).reason)
        self.assertEqual('CERTIFICATE_UNBOUND', self.decision(self.material.new, fingerprint=False).reason)
        self.assertEqual('CERTIFICATE_UNBOUND',
                         self.decision(self.material.new, fingerprint=sha256(self.material.old)).reason)
        self.assertEqual(2, len(self.directory_calls))

    def test_issuer_crl_revokes_only_the_affected_leaf(self):
        m = self.material
        revoked = signed_crl(m.old_issuer, m.old_issuer_key, m.now, revoked=m.old.serial_number, number=2)
        with self.store.connect() as db:
            db.execute('UPDATE pki_retained_authorities SET crl=?,crl_number=2', (revoked,))
        self.assertEqual('CERTIFICATE_UNBOUND', self.decision(m.old).reason)
        self.assertEqual('POLICY_ALLOW', self.decision(m.new).reason)

    def test_crl_state_checked_again_after_directory_lookup(self):
        m = self.material
        revoked = signed_crl(m.new_root, m.new_root_key, m.now, revoked=m.new_issuer.serial_number, number=2)

        def revoke_issuer():
            with self.store.connect() as db:
                db.execute('UPDATE pki_root_crls SET crl=?,number=2 WHERE root_sha256=?',
                           (revoked, sha256(m.new_root)))

        self.assertEqual('CERTIFICATE_BINDING_CHANGED', self.decision(m.new, directory_change=revoke_issuer).reason)
        self.assertEqual('POLICY_ALLOW', self.decision(m.old).reason)

    def test_expired_or_wrong_issuer_crl_denies_the_retained_chain(self):
        m = self.material
        expired = signed_crl(m.old_issuer, m.old_issuer_key, m.now - timedelta(days=2))
        for invalid in (expired, m.successor[2]):
            with self.subTest(crl_type='expired' if invalid == expired else 'wrong issuer'):
                with self.store.connect() as db:
                    db.execute('UPDATE pki_retained_authorities SET crl=?', (invalid,))
                self.assertEqual('CERTIFICATE_UNBOUND', self.decision(m.old).reason)
                self.assertEqual('POLICY_ALLOW', self.decision(m.new).reason)

    def test_retention_refuses_to_replace_the_previous_authority(self):
        with self.assertRaisesRegex(PKIError, 'PREVIOUS_AUTHORITY_STILL_RETAINED'):
            retain_current_authority(self.temp_copy.name, sha256(self.material.new_issuer))
        self.assertEqual('POLICY_ALLOW', self.decision(self.material.old).reason)
