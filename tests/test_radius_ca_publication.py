"""Verify the two signed HTTPS feeds and transactional retained CRL updates."""
import base64
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import secrets
import ssl
import tempfile
import threading
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from kaname.crl_distribution import public_crls
from kaname.device_enrollment import DeviceEnrollment
from kaname.operations import Operations
from kaname.pki import PKIService, public_der
from kaname.radius_trust import import_retained_crls
from kaname.server import DevelopmentServer
from kaname.store import Store
from tests.test_radius_overlap import rollover_fixture, sha256, signed_crl
from tools.linux_initialize import create_web_certificate
from tools.radius_ca_stage import stage_issuer


class CAPublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.material = rollover_fixture(cls.root, secrets.token_hex(32))
        create_web_certificate(cls.root, 'kaname.lab.example.test', '127.0.0.1')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name)
        with self.material.store.connect() as source, self.store.connect() as dest:
            source.backup(dest)

    def read_crl(self, response, name):
        return x509.load_der_x509_crl(base64.b64decode(response[name], validate=True))

    def test_refresh_preserves_signed_entries_and_scopes_revocations_to_the_active_issuer(self):
        m = self.material
        pki = PKIService(self.store.root)
        key = serialization.load_pem_private_key(m.new_authority[2], m.password)
        external_serial = 0x72AC
        existing = signed_crl(m.new_issuer, key, m.now, revoked=external_serial, number=2, days=3)
        with self.store.connect() as db:
            db.execute('UPDATE pki_authority SET crl=?,crl_number=2 WHERE id=1', (existing,))
        old_serials = {entry.serial_number for entry in x509.load_pem_x509_crl(m.active[2])}
        self.assertTrue(old_serials)
        retained = public_crls(self.store.root, issuer_sha256=sha256(m.old_issuer))
        pki.revoke(format(m.new.serial_number, 'x'), m.password, now=m.now)
        refreshed = x509.load_pem_x509_crl(pki.refresh_crl(m.password, now=m.now))
        self.assertEqual({external_serial, m.new.serial_number}, {entry.serial_number for entry in refreshed})
        self.assertEqual(x509.load_pem_x509_crl(existing).next_update_utc, refreshed.next_update_utc)
        self.assertTrue(refreshed.is_signature_valid(m.new_issuer.public_key()))
        self.assertEqual(retained, public_crls(self.store.root, issuer_sha256=sha256(m.old_issuer)))

    def test_device_maintenance_retires_both_generations_and_publishes_only_active_revocations(self):
        m = self.material
        devices = DeviceEnrollment(Operations(self.store))
        devices.unlock_signer(m.password, 'rollover-test')
        old_serial, new_serial = (format(c.serial_number, 'x') for c in (m.old, m.new))
        retained = public_crls(self.store.root, issuer_sha256=sha256(m.old_issuer))
        with self.store.connect() as db:
            db.execute('INSERT INTO device_retirements VALUES (?,?)', (old_serial, m.now.isoformat()))
        devices.maintenance()
        with self.store.connect() as db:
            self.assertEqual(1, db.execute('SELECT crl_number FROM pki_authority WHERE id=1').fetchone()[0])
            db.execute('INSERT INTO device_retirements VALUES (?,?)', (new_serial, m.now.isoformat()))
        devices.maintenance()
        with self.store.connect() as db:
            current, number = db.execute('SELECT crl,crl_number FROM pki_authority WHERE id=1').fetchone()
            retired = db.execute('SELECT count(*) FROM pki_certificates WHERE serial IN (?,?) AND revoked_at IS NOT NULL',
                                 (old_serial, new_serial)).fetchone()[0]
        self.assertEqual(2, retired)
        self.assertEqual(2, number)
        self.assertEqual({m.new.serial_number}, {entry.serial_number for entry in x509.load_pem_x509_crl(current)})
        self.assertEqual(retained, public_crls(self.store.root, issuer_sha256=sha256(m.old_issuer)))

    @unittest.skipUnless(os.name == 'posix', 'Private POSIX staging directory')
    def test_stage_issuer_under_existing_root_without_mutating_authority(self):
        m = self.material
        expected = sha256(m.new_issuer)
        database = self.store.root / 'kaname.sqlite3'
        before = database.read_bytes()
        output = self.store.root / 'issuer-candidate'
        with self.assertRaises(ValueError):
            stage_issuer(self.store.root, output, expected, b'this-passphrase-is-incorrect')
        self.assertFalse(output.exists())
        result = stage_issuer(self.store.root, output, expected, m.password)
        issuer = x509.load_pem_x509_certificate((output / 'issuer-ca.pem').read_bytes())
        root = x509.load_pem_x509_certificate((output / 'root-ca.pem').read_bytes())
        key_data = (output / 'issuer-key.encrypted.pem').read_bytes()
        key = serialization.load_pem_private_key(key_data, m.password)
        self.assertEqual(sha256(m.new_root), sha256(root))
        self.assertNotEqual(expected, sha256(issuer))
        self.assertEqual(result['predecessor_issuer_sha256'], expected)
        issuer.verify_directly_issued_by(root)
        self.assertEqual(public_der(key.public_key()), public_der(issuer.public_key()))
        self.assertTrue(x509.load_pem_x509_crl((output / 'issuer-crl.pem').read_bytes()).is_signature_valid(issuer.public_key()))
        self.assertEqual(before, database.read_bytes())

    def test_https_selects_the_exact_issuer_and_keeps_the_existing_default(self):
        m = self.material
        server = DevelopmentServer(self.store.root, 0, tls_cert=self.root/'web.crt', tls_key=self.root/'web.key')
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        context = ssl.create_default_context(cafile=str(self.root/'web.crt'))

        def get(path):
            with closing(http.client.HTTPSConnection('127.0.0.1', server.server_port, context=context, timeout=5)) as client:
                client.request('GET', '/api/public/crls' + path)
                response = client.getresponse()
                self.assertIsNone(response.getheader('Set-Cookie'))
                return response.status, json.loads(response.read())

        for suffix, root, issuer in (('', m.new_root, m.new_issuer),
                                     ('/' + sha256(m.new_issuer), m.new_root, m.new_issuer),
                                     ('/' + sha256(m.old_issuer), m.old_root, m.old_issuer)):
            with self.subTest(suffix=suffix):
                status, result = get(suffix)
                self.assertEqual(200, status)
                self.assertEqual({'version', 'root_crl', 'issuer_crl'}, set(result))
                self.assertTrue(self.read_crl(result, 'root_crl').is_signature_valid(root.public_key()))
                self.assertTrue(self.read_crl(result, 'issuer_crl').is_signature_valid(issuer.public_key()))
        self.assertEqual(404, get('/' + '1'*64)[0])
        self.assertEqual(400, get('/' + sha256(m.old_issuer) + '?x=1')[0])

    def test_signed_import_is_atomic_and_cannot_remove_prior_revocations(self):
        m = self.material
        old = sha256(m.old_issuer)
        before = public_crls(self.store.root, issuer_sha256=old)
        root_next = signed_crl(m.old_root, m.old_root_key, m.now, revoked=m.old_issuer.serial_number, number=2, days=30)
        stripped = signed_crl(m.old_issuer, m.old_issuer_key, m.now, revoked=m.old.serial_number,
                              number=m.active[3] + 1)
        with self.assertRaisesRegex(ValueError, 'CRL_ROLLBACK_OR_REMOVED_REVOCATION'):
            import_retained_crls(self.store.root, old, root_crl=root_next, issuer_crl=stripped)
        self.assertEqual(before, public_crls(self.store.root, issuer_sha256=old))
        merged = signed_crl(m.old_issuer, m.old_issuer_key, m.now, revoked=m.old.serial_number,
                            number=m.active[3] + 1, entries=x509.load_pem_x509_crl(m.active[2]))
        self.assertEqual(['root', 'issuer'], import_retained_crls(
            self.store.root, old, root_crl=root_next, issuer_crl=merged)['updated'])
        self.assertEqual([], import_retained_crls(self.store.root, old, root_crl=root_next, issuer_crl=merged)['updated'])
        result = public_crls(self.store.root, issuer_sha256=old)
        self.assertIsNotNone(self.read_crl(result, 'root_crl').get_revoked_certificate_by_serial_number(m.old_issuer.serial_number))
        self.assertIsNotNone(self.read_crl(result, 'issuer_crl').get_revoked_certificate_by_serial_number(m.old.serial_number))
