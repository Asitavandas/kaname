"""Test the same-root operator transition against disposable PKI and state."""

from datetime import timedelta
import hashlib
from pathlib import Path
import tempfile
import unittest

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa

from kaname.device_enrollment import DeviceEnrollment
from kaname.operations import Operations
from kaname.pki import PKIError, PKIService, instant
from kaname.radius_trust import authority_rows, validated_lists
from kaname.root_crl import RootCRLService
from tests.helpers import config
from tests.test_pki import PASSWORD, csr
from tools.radius_ca_stage import stage_issuer
from tools.radius_same_root_transition import fingerprint, refresh_retained, transition


class SameRootTransitionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'state'
        self.state.mkdir(mode=0o700)
        self.now = instant()
        self.store = PKIService(self.state).store
        self.pki = PKIService(self.state)
        self.store.save(0, config=config())
        self.pki.initialize(PASSWORD, now=self.now)
        with self.store.connect() as db:
            root, key, issuer = db.execute('SELECT root_cert,root_key,issuer_cert FROM pki_authority').fetchone()
        self.old = fingerprint(issuer)
        self.root_fingerprint = fingerprint(root)
        self.original_root_key = key
        RootCRLService(self.state).refresh(PASSWORD, self.root_fingerprint, initialize=True, now=self.now)
        self.devices = DeviceEnrollment(Operations(self.store))
        self.devices.unlock_signer(PASSWORD, 'fixture')
        self.candidate = self.root / 'candidate'
        info = stage_issuer(self.state, self.candidate, self.old, PASSWORD, now=self.now)
        self.new = info['issuer']['fingerprint_sha256']
        self.manifest = hashlib.sha256((self.candidate / 'manifest.json').read_bytes()).hexdigest()

    def test_same_root_switch_and_rollback_keep_public_ledger_and_live_signer(self):
        future = self.now + timedelta(hours=13)
        old_backup = self.root / 'old-backup'
        old_server = self.pki.issue_radius(csr(rsa.generate_private_key(65537, 2048)), PASSWORD, now=self.now)
        report = transition(self.state, self.candidate, self.manifest, old_backup, PASSWORD, now=future)
        self.assertEqual(report['active_issuer_sha256'], self.new)
        self.assertGreater(report['active_issuer_crl'], 1)
        with RootCRLService(self.state).connect() as db:
            rows = authority_rows(db)
            self.assertEqual([identity for identity, _ in rows], [self.new, self.old])
            for _, material in rows:
                root, _, _, (revocations, _) = validated_lists(db, material, future)
                self.assertEqual(fingerprint(material[0]), self.root_fingerprint)
                self.assertGreater(revocations.next_update_utc, future + timedelta(hours=12))
            self.assertEqual(db.execute('SELECT root_key FROM pki_authority').fetchone()[0], self.original_root_key)
            signer, _, _ = self.devices._issuer(db, future)
            self.assertEqual(fingerprint(rows[0][1][1]), self.new)
            self.assertEqual(signer, x509.load_pem_x509_certificate(rows[0][1][1]))
        issued = self.pki.issue_radius(csr(rsa.generate_private_key(65537, 2048)), PASSWORD, now=future)
        serial = format(x509.load_pem_x509_certificate(old_server).serial_number, 'x')
        retired = future + timedelta(minutes=1)
        with self.store.connect() as db:
            db.execute("UPDATE pki_certificates SET revoked_at=?,reason='superseded' WHERE serial=?", (retired.isoformat(), serial))
        refreshed = refresh_retained(self.state, old_backup, report['rollback_manifest_sha256'], PASSWORD, now=retired)
        self.assertGreater(refreshed['retained_issuer_crl'], report['retained_issuer_crl'])
        restored = transition(self.state, old_backup, report['rollback_manifest_sha256'], self.root / 'new-backup',
                              PASSWORD, now=retired + timedelta(minutes=1))
        self.assertEqual(restored['active_issuer_sha256'], self.old)
        with RootCRLService(self.state).connect() as db:
            rows = authority_rows(db)
            self.assertEqual([identity for identity, _ in rows], [self.old, self.new])
            crl = x509.load_pem_x509_crl(rows[0][1][2])
            self.assertIsNotNone(crl.get_revoked_certificate_by_serial_number(int(serial, 16)))
            self.assertIsNotNone(db.execute('SELECT 1 FROM pki_certificates WHERE certificate=?', (issued,)).fetchone())
            signer, _, _ = self.devices._issuer(db, retired + timedelta(minutes=1))
            self.assertEqual(signer, x509.load_pem_x509_certificate(rows[0][1][1]))

    def test_wrong_manifest_refuses_without_changing_current_authority(self):
        backup = self.root / 'never-created'
        with self.assertRaisesRegex(PKIError, 'ISSUER_MANIFEST_CHANGED'):
            transition(self.state, self.candidate, '0' * 64, backup, PASSWORD, now=self.now)
        self.assertFalse(backup.exists())
        with RootCRLService(self.state).connect() as db:
            self.assertEqual([identity for identity, _ in authority_rows(db)], [self.old])
