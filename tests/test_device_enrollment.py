"""Real CA/CSR transactions with synthetic AD identities, never customer AD."""
import base64
import io
import json
import shutil
import sqlite3
import tempfile
import threading
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, rsa, padding

from kaname.device_enrollment import DeviceEnrollment
from kaname.directory import DirectoryError
from kaname.directory_linux_helper import Reader
from kaname.enrollment import EnrollmentError, EnrollmentService
from kaname.operations import Operations
from kaname.pki import PKIService
from kaname.radius import CertificateReference
from kaname.radius_registry import CertificateRegistry
from kaname.store import Store
from tools.linux_initialize import create_web_certificate
from .test_enrollment import PASSWORD, request
from .test_directory import connection
from .test_radius_live import live_account, GROUP, GUID, SID, attributes
from .helpers import config

PRINCIPAL='PC01$@LAB.EXAMPLE'


class DeviceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base=tempfile.TemporaryDirectory()
        store=Store(cls.base.name); store.save(0,config=config())
        Operations(store).save_directory(1,connection()|{'search_base':'','sync_minutes':15,'check_minutes':5,'automatic_sync':False})
        PKIService(cls.base.name).initialize(PASSWORD)

    @classmethod
    def tearDownClass(cls): cls.base.cleanup()

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        shutil.copytree(self.base.name,self.temp.name,dirs_exist_ok=True)
        self.account=live_account(); self.connections=[]
        def resolve(connection,cfg,**kwargs):
            self.connections.append(connection)
            self.assertIn(kwargs['computer_sam'].upper(), {'PC01$','PC02$'})
            return self.account
        self.service=DeviceEnrollment(Operations(Store(self.temp.name)),resolver=resolve)
        self.service.unlock_signer(PASSWORD,'test')
        self.fields={'id':'','version':0,'name':'Pilot computers','group_sid':GROUP,'validity_days':90,'renew_before_days':30,'enabled':True}
        self.profile=self.service.save_profile(self.fields,'test')
        self.key=ec.generate_private_key(ec.SECP256R1())

    def proof(self,key,payload):
        raw=base64.b64decode(payload)
        signature=key.sign(raw,padding.PKCS1v15(),hashes.SHA256()) if isinstance(key,rsa.RSAPrivateKey) else key.sign(raw,ec.ECDSA(hashes.SHA256()))
        return base64.b64encode(signature).decode()

    def prepare_enrollment(self, key, principal=PRINCIPAL, *, csr=None):
        csr = csr or request(key).decode()
        challenge = self.service.challenge(principal, {'profile_id': self.profile['id'], 'csr': csr})
        return {'challenge_id': challenge['challenge_id'], 'csr': csr, 'proof': self.proof(key, challenge['payload'])}

    def enrollment(self,key=None,principal=PRINCIPAL):
        value = self.prepare_enrollment(key or self.key, principal)
        return self.service.issue(principal,value),value

    def receipt(self,result,key=None,principal=PRINCIPAL):
        return self.service.receipt(principal,{'serial':result['serial'],'proof':self.proof(key or self.key,result['receipt_payload'])})

    def reject(self,code,fn):
        with self.assertRaises(EnrollmentError) as error: fn()
        self.assertEqual(code,error.exception.code)

    def count(self):
        with self.service.store.connect() as db: return db.execute('SELECT count(*) FROM pki_certificates').fetchone()[0]

    def issue_concurrently(self, requests):
        # Rendezvous at AD resolution, before the serialized database write.
        # This makes the competing in-flight requests deterministic.
        together = threading.Barrier(len(requests), timeout=8)
        resolver = self.service.resolver

        def resolve(*args, **kwargs):
            result = resolver(*args, **kwargs)
            together.wait()
            return result

        def issue(value):
            try:
                return self.service.issue(PRINCIPAL, value), None
            except EnrollmentError as error:
                return None, error.code

        with patch.object(self.service, 'resolver', resolve), ThreadPoolExecutor(max_workers=len(requests)) as pool:
            return list(pool.map(issue, requests))

    def test_profile_read_waits_out_service_writer_without_sqlite_reader_race(self):
        # Deterministic rollback-journal collision, not a timing-dependent load
        # rerun. Short fixture SQLite timeout exposes the same connection race
        # quickly; production timeout and journal configuration are unchanged.
        ready, release = threading.Event(), threading.Event()
        connect = sqlite3.connect
        def short_connect(*args, **kwargs):
            kwargs['timeout'] = .03
            return connect(*args, **kwargs)
        def writer():
            with self.service.write_lock, self.service.store.connect() as db:
                db.execute('BEGIN EXCLUSIVE')
                db.execute("UPDATE state SET revision=revision WHERE id=1")
                ready.set()
                if not release.wait(3):
                    raise AssertionError('Fixture writer was not released')
        with patch('kaname.store.sqlite3.connect', short_connect), ThreadPoolExecutor(max_workers=2) as pool:
            writing = pool.submit(writer)
            try:
                self.assertTrue(ready.wait(2))
                reading = pool.submit(self.service.profile, self.profile['id'])
                with self.assertRaises(FutureTimeout):
                    reading.result(timeout=.15)
            finally:
                release.set()
            writing.result(timeout=2)
            self.assertEqual(self.profile['id'], reading.result(timeout=2)['id'])
        with self.service.store.connect() as db:
            self.assertEqual('delete', db.execute('PRAGMA journal_mode').fetchone()[0])
            self.assertEqual('ok', db.execute('PRAGMA integrity_check').fetchone()[0])

    def test_external_storage_lock_is_retryable_and_does_not_issue(self):
        connect = sqlite3.connect
        def short_connect(*args, **kwargs):
            kwargs['timeout'] = .03
            return connect(*args, **kwargs)
        before = self.service.store.snapshot(), self.service.store.audit(), self.count()
        with connect(self.service.store.path) as writer:
            writer.execute('BEGIN EXCLUSIVE')
            with patch('kaname.store.sqlite3.connect', short_connect):
                self.reject('DEVICE_BUSY', lambda: self.service.profile(self.profile['id']))
                self.reject('DEVICE_BUSY', lambda: self.service.request_renewal('1', 'test'))
        self.assertEqual(before, (self.service.store.snapshot(), self.service.store.audit(), self.count()))

    def test_database_admission_timeout_is_bounded_and_retryable(self):
        with patch.object(self.service, 'write_lock') as lock:
            lock.acquire.return_value = False
            self.reject('DEVICE_BUSY', lambda: self.service.profile(self.profile['id']))
            lock.acquire.assert_called_once_with(timeout=3)
            lock.release.assert_not_called()

    def test_storage_error_does_not_mask_non_lock_failure_or_retain_turn(self):
        with self.assertRaises(sqlite3.OperationalError):
            with self.service.transaction() as db:
                db.execute('SELECT * FROM nonexistent_storage_fixture')
        self.assertEqual(self.profile['id'], self.service.profile(self.profile['id'])['id'])

    def test_live_ad_query_does_not_hold_database_turn(self):
        original = self.service.resolver
        def resolve(*args, **kwargs):
            self.assertTrue(self.service.write_lock.acquire(blocking=False))
            self.service.write_lock.release()
            return original(*args, **kwargs)
        self.service.resolver = resolve
        self.enrollment()

    def test_failed_write_rolls_back_and_releases_turn(self):
        before = self.service.store.audit()
        with self.assertRaisesRegex(RuntimeError, 'fixture rollback'):
            with self.service.transaction() as db:
                db.execute("INSERT INTO audit(event, revision) VALUES ('storage_fixture_rollback', 0)")
                raise RuntimeError('fixture rollback')
        self.assertEqual(before, self.service.store.audit())
        self.assertEqual(self.profile['id'], self.service.profile(self.profile['id'])['id'])

    def test_computer_binding_installed_receipt_and_restart_idempotency(self):
        result,value=self.enrollment()
        self.assertEqual('issued',self.service.status()['devices'][0]['status'])
        cert=x509.load_pem_x509_certificate(result['certificate'].encode())
        self.assertIn('AuthWire computer '+GUID,cert.subject.rfc4514_string())
        self.assertNotIn('Forged',cert.subject.rfc4514_string())
        issuer=x509.load_pem_x509_certificate(self.service.pki.public_bundle()['issuer-ca.pem'])
        binding=CertificateRegistry(self.service.store).lookup(CertificateReference(issuer.fingerprint(hashes.SHA256()).hex(),result['serial']))
        self.assertEqual((GUID,SID,'computer'),(binding.object_guid,binding.sid,binding.kind))
        self.assertEqual(result,self.service.issue(PRINCIPAL,value))
        restarted=DeviceEnrollment(self.service.operations,resolver=self.service.resolver)
        self.assertEqual(result,restarted.issue(PRINCIPAL,value))
        self.assertEqual(1,self.count())
        self.receipt(result)
        status=self.service.status()['devices'][0]
        self.assertEqual('installed',status['status'])
        self.assertEqual(PRINCIPAL.casefold(),status['principal'])
        self.assertEqual('pc01',status['display_name'])
        audits=len(self.service.store.audit()); self.receipt(result)
        self.assertEqual(audits,len(self.service.store.audit()))
        self.assertTrue(all(x['password']=='' for x in self.connections))

    def test_parallel_machine_requests_with_same_csr_share_one_issuance(self):
        first = self.prepare_enrollment(self.key)
        second_challenge = self.prepare_enrollment(self.key, csr=first['csr'])
        self.assertNotEqual(first['challenge_id'], second_challenge['challenge_id'])

        replies = self.issue_concurrently([first, first, second_challenge])
        issued = replies[0][0]
        self.assertIsNotNone(issued)
        self.assertEqual([(issued, None)] * 3, replies)
        self.receipt(issued)

        with self.service.store.connect() as db:
            for table in ('pki_certificates', 'pki_client_keys', 'radius_certificate_bindings', 'device_issuances'):
                self.assertEqual(1, db.execute('SELECT count(*) FROM ' + table).fetchone()[0], table)
            self.assertEqual([], db.execute('PRAGMA foreign_key_check').fetchall())
            for prefix in ('device_certificate_issued:', 'device_certificate_installed:'):
                self.assertEqual(1, db.execute('SELECT count(*) FROM audit WHERE event=?',
                                              (prefix + issued['serial'],)).fetchone()[0])

    def test_parallel_machine_renewals_with_different_keys_create_one_successor(self):
        previous, _ = self.enrollment()
        self.receipt(previous)
        self.service.request_renewal(previous['serial'], 'test')
        keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(3)]
        requests = [self.prepare_enrollment(key) for key in keys]

        replies = self.issue_concurrently(requests)
        winners = [i for i, (reply, _) in enumerate(replies) if reply is not None]
        self.assertEqual(1, len(winners), replies)
        winner = winners[0]
        successor, _ = replies[winner]
        self.assertCountEqual([None, 'DEVICE_INSTALLATION_PENDING', 'DEVICE_INSTALLATION_PENDING'],
                              [error for _, error in replies])
        self.assertNotEqual(previous['serial'], successor['serial'])

        with self.service.store.connect() as db:
            self.assertEqual([], db.execute('SELECT serial FROM device_retirements').fetchall())
        self.assertEqual(successor, self.service.issue(PRINCIPAL, requests[winner]))
        self.receipt(successor, key=keys[winner])
        self.receipt(successor, key=keys[winner])
        for i, value in enumerate(requests):
            if i != winner:
                self.reject('DEVICE_RENEWAL_NOT_DUE', lambda: self.service.issue(PRINCIPAL, value))

        with self.service.store.connect() as db:
            for table in ('pki_certificates', 'pki_client_keys', 'radius_certificate_bindings'):
                self.assertEqual(2, db.execute('SELECT count(*) FROM ' + table).fetchone()[0], table)
            self.assertEqual([(previous['serial'],)], db.execute('SELECT serial FROM device_retirements').fetchall())
            self.assertEqual(1, db.execute('SELECT count(*) FROM audit WHERE event=?',
                                          ('device_certificate_installed:' + successor['serial'],)).fetchone()[0])

    def test_admin_requested_renewal_keeps_current_certificate_until_cutover(self):
        first,_=self.enrollment()
        self.receipt(first)
        requested=self.service.request_renewal(first['serial'],'test')
        self.assertTrue(requested['renewal_due'])
        self.assertEqual('renewal_due',self.service.status()['devices'][0]['status'])
        self.assertTrue(self.receipt(first)['renew_now'])
        second_key=ec.generate_private_key(ec.SECP256R1())
        second,_=self.enrollment(key=second_key)
        self.assertNotEqual(first['serial'],second['serial'])
        self.receipt(second,key=second_key)
        self.assertEqual('installed',self.service.status()['devices'][0]['status'])
        with self.service.store.connect() as db:
            old=db.execute('SELECT revoked_at FROM pki_certificates WHERE serial=?',(first['serial'],)).fetchone()
            retirement=db.execute('SELECT retire_at FROM device_retirements WHERE serial=?',(first['serial'],)).fetchone()
        self.assertIsNone(old[0])
        self.assertIsNotNone(retirement)

    def test_archived_revoked_certificate_is_hidden_but_retained_in_crl_and_audit(self):
        result,_=self.enrollment()
        self.receipt(result)
        self.service.pki.revoke(result['serial'],PASSWORD,reason='superseded',actor='test')
        self.assertEqual('revoked',self.service.status()['devices'][0]['status'])
        archived=self.service.pki.archive_revoked(result['serial'],actor='test')
        self.assertFalse(archived['already_archived'])
        self.assertEqual(0,self.service.status()['total'])
        self.assertEqual(0,EnrollmentService.certificates(self.service.store)['total'])
        with self.service.store.connect() as db:
            row=db.execute('SELECT revoked_at,archived_at FROM pki_certificates WHERE serial=?',(result['serial'],)).fetchone()
        self.assertIsNotNone(row[0]); self.assertIsNotNone(row[1])
        crl=x509.load_pem_x509_crl(self.service.pki.public_bundle()['issuer-crl.pem'])
        self.assertIn(int(result['serial'],16),[item.serial_number for item in crl])
        self.assertTrue(any('pki_certificate_archived:'+result['serial'] in item['event'] for item in self.service.store.audit()))

    def test_only_issuer_key_is_sealed_and_lock_prevents_issuance(self):
        with self.service.store.connect() as db:
            row=db.execute('SELECT key_sealed FROM device_signer').fetchone()[0]
            self.assertNotIn(PASSWORD,row)
            self.assertNotIn(b'PRIVATE KEY',row)
        self.assertNotIn(PASSWORD.decode(),json.dumps(self.service.status())+json.dumps(self.service.store.audit()))
        self.service.lock_signer('test')
        self.reject('DEVICE_SIGNER_LOCKED',lambda:self.enrollment())
        self.assertEqual(0,self.count())

    def test_wrong_proof_csr_identity_expiry_and_foreign_session_reject(self):
        csr=request(self.key).decode(); ch=self.service.challenge(PRINCIPAL,{'profile_id':self.profile['id'],'csr':csr})
        value={'challenge_id':ch['challenge_id'],'csr':csr,'proof':self.proof(self.key,ch['payload'])}
        self.reject('DEVICE_KEY_PROOF_REJECTED',lambda:self.service.issue(PRINCIPAL,value|{'proof':base64.b64encode(b'bad').decode()}))
        self.reject('DEVICE_CHALLENGE_REJECTED',lambda:self.service.issue('PC02$@LAB.EXAMPLE',value))
        self.reject('DEVICE_CHALLENGE_REJECTED',lambda:self.service.issue(PRINCIPAL,value|{'csr':request().decode()}))
        with self.service.store.connect() as db: db.execute('UPDATE device_challenges SET expires=0')
        self.reject('DEVICE_CHALLENGE_REJECTED',lambda:self.service.issue(PRINCIPAL,value))
        self.assertEqual(0,self.count())

    def test_users_disabled_group_removed_and_ad_failure_cannot_issue(self):
        for account in (live_account(kind='user'),live_account(enabled=False),live_account(security_group_sids=frozenset())):
            self.account=account; self.reject('DEVICE_IDENTITY_REJECTED',lambda:self.enrollment())
        self.reject('DEVICE_IDENTITY_REJECTED',lambda:self.service.challenge('alice@LAB.EXAMPLE',{'profile_id':self.profile['id'],'csr':request().decode()}))
        self.service.resolver=lambda *args,**kwargs: (_ for _ in ()).throw(DirectoryError('AD_TIMEOUT'))
        self.reject('DEVICE_DIRECTORY_UNAVAILABLE',lambda:self.enrollment())
        self.assertEqual(0,self.count())

    def test_profile_version_change_between_challenge_and_issue(self):
        csr=request(self.key).decode(); ch=self.service.challenge(PRINCIPAL,{'profile_id':self.profile['id'],'csr':csr})
        self.service.save_profile(self.fields|self.profile|{'name':'Changed'},'test')
        self.reject('REVISION_CONFLICT',lambda:self.service.issue(PRINCIPAL,{'challenge_id':ch['challenge_id'],'csr':csr,'proof':self.proof(self.key,ch['payload'])}))
        self.reject('REVISION_CONFLICT',lambda:self.service.save_profile(self.fields|self.profile,'test'))

    def test_revocation_cannot_be_resurrected_by_retry_or_receipt(self):
        result,value=self.enrollment(); self.service.pki.revoke(result['serial'],PASSWORD)
        self.reject('DEVICE_CERTIFICATE_REVOKED',lambda:self.service.issue(PRINCIPAL,value))
        self.reject('DEVICE_IDENTITY_REJECTED',lambda:self.receipt(result))
        self.assertEqual('revoked',self.service.status()['devices'][0]['status'])

    def test_new_key_renewal_retains_old_until_receipt_then_signed_retirement(self):
        old,_=self.enrollment()
        newkey=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        self.reject('DEVICE_INSTALLATION_PENDING',lambda:self.enrollment(newkey))
        self.receipt(old)
        self.reject('DEVICE_RENEWAL_NOT_DUE',lambda:self.enrollment(newkey))
        future=datetime.now(timezone.utc)+timedelta(days=70)
        with patch('kaname.device_enrollment.instant',return_value=future):
            new,_=self.enrollment(newkey); self.receipt(new,newkey)
        self.assertNotEqual(old['serial'],new['serial'])
        with self.service.store.connect() as db:
            self.assertIsNone(db.execute('SELECT revoked_at FROM pki_certificates WHERE serial=?',(old['serial'],)).fetchone()[0])
            db.execute('UPDATE device_retirements SET retire_at=?',((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),))
        self.service.maintenance()
        crl=x509.load_pem_x509_crl(self.service.pki.public_bundle()['issuer-crl.pem'])
        self.assertIn(int(old['serial'],16),[row.serial_number for row in crl])
        self.assertEqual('revoked',next(x for x in self.service.status()['devices'] if x['serial']==old['serial'])['status'])

    def test_identity_change_even_same_principal_cannot_get_old_certificate(self):
        result,value=self.enrollment()
        self.account=live_account(object_guid=str(uuid.UUID(int=2002)),sid='S-1-5-21-1-2-3-2002')
        self.reject('DEVICE_IDENTITY_REJECTED',lambda:self.service.issue(PRINCIPAL,value))
        self.assertEqual(1,self.count())

    def test_certificate_and_binding_rollback_on_audit_failure(self):
        csr=request(self.key).decode(); ch=self.service.challenge(PRINCIPAL,{'profile_id':self.profile['id'],'csr':csr})
        with patch.object(self.service.pki,'_audit',side_effect=RuntimeError('fixture audit outage')):
            with self.assertRaises(RuntimeError):self.service.issue(PRINCIPAL,{'challenge_id':ch['challenge_id'],'csr':csr,'proof':self.proof(self.key,ch['payload'])})
        self.assertEqual(0,self.count())
        with self.service.store.connect() as db:self.assertEqual(0,db.execute('SELECT count(*) FROM radius_certificate_bindings').fetchone()[0])

    def test_deployment_contains_only_public_certificates_and_requires_signing(self):
        tlsdir=Path(self.temp.name)/'tls';tlsdir.mkdir()
        create_web_certificate(tlsdir,'authwire.lab.example','127.0.0.1')
        data=self.service.package(self.profile['id'],hostname='authwire.lab.example',port=8765,tls_pem=(tlsdir/'web.crt').read_bytes())
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual({'AuthWire-Client.ps1','Install-AuthWire.ps1','config.json','root-ca.pem','issuer-ca.pem','https-trust.pem','README.txt','SHA256SUMS.txt'},set(archive.namelist()))
            for name in archive.namelist():self.assertNotIn(b'PRIVATE KEY',archive.read(name))
            self.assertIn(b'AllSigned',archive.read('Install-AuthWire.ps1'))
            self.assertIn(b'Authenticode',archive.read('README.txt'))
            self.assertIn(b'authwire.lab.example',archive.read('config.json'))
            installer=archive.read('Install-AuthWire.ps1')
            self.assertNotIn(b'__AUTHWIRE_ASSET_HASHES__',installer)
            self.assertIn(__import__('hashlib').sha256(archive.read('config.json')).hexdigest().encode(),installer)
            self.assertIn(b'modified after signing',installer)
            self.assertNotIn(b"New-CimInstance -Namespace 'Root/Microsoft/Windows/TaskScheduler'",installer)
            self.assertEqual(6,installer.count(b'New-ScheduledTaskTrigger'))
            self.assertIn(b"Start-AuthWireEnrollmentForBoot 'AuthWire Certificate Enrollment'",installer)
            self.assertIn(b'LastBootUpTime',installer)
            self.assertIn(b"@('Running','Queued')",installer)
            self.assertIn(b'LastRunTime -ge $boot',installer)
            self.assertIn(b'-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries',installer)
            client=archive.read('AuthWire-Client.ps1')
            self.assertEqual(Path('kaname/device_client/AuthWire-Client.ps1').read_bytes(), client)
            self.assertIn(b'renew_now',client)
            self.assertEqual(2,client.count(b"Post-Json '/api/device/session'"))
            self.assertIn(b"$session.Dispose(); $session = New-Object AuthWireSspi($config.spn)",client)
            self.assertIn(b"$retryState['server_error']",client)
            self.assertIn(b"$status['server_error']",client)
            self.assertIn(b'AtomicReplace',client)
            self.assertNotIn(b'[IO.File]::Replace($temporary,$target,$null)',client)
            self.assertIn(b"$stage = 'persist_installed'",client)
        self.reject('DEVICE_TLS_NAME_MISMATCH',lambda:self.service.package(self.profile['id'],hostname='wrong.lab.example',port=8765,tls_pem=(tlsdir/'web.crt').read_bytes()))

    def test_machine_sam_ldap_resolution_no_caller_guid(self):
        import types
        reader=Reader(None,types.SimpleNamespace(SCOPE_SUBTREE=2,SCOPE_BASE=0),None)
        calls=[];dn='CN=PC01,DC=lab,DC=example'
        def search(base,scope,filter_value,attrs):
            calls.append(filter_value)
            return [(dn,attributes()|{'samaccountname':[b'PC01$']})],[]
        reader.search=search
        account=reader.computer('lab.example','PC01$')
        self.assertEqual((GUID,'computer'),(account['object_guid'],account['kind']))
        self.assertIn('(sAMAccountName=PC01$)',calls[0])
        with self.assertRaises(DirectoryError):reader.computer('lab.example','*)(objectClass=*)')

    def test_expired_uninstalled_request_can_recover_with_new_key_and_fresh_ad(self):
        old,_=self.enrollment()
        future=datetime.now(timezone.utc)+timedelta(days=91)
        with patch('kaname.device_enrollment.instant',return_value=future):
            new,_=self.enrollment(ec.generate_private_key(ec.SECP256R1()))
        self.assertNotEqual(old['serial'],new['serial'])
        self.assertGreaterEqual(len(self.connections),4)

    def test_same_expired_pending_csr_stays_rejected_until_fresh_key_retry(self):
        old,value=self.enrollment()
        future=datetime.now(timezone.utc)+timedelta(days=91)
        before=len(self.connections)
        with patch('kaname.device_enrollment.instant',return_value=future):
            for _ in range(2):
                self.reject('DEVICE_CERTIFICATE_EXPIRED',lambda:self.service.issue(PRINCIPAL,value))
            self.assertEqual(1,self.count())
            new,key_request=self.enrollment(ec.generate_private_key(ec.SECP256R1()))
            self.assertNotEqual(old['serial'],new['serial'])
            self.assertGreater(len(self.connections),before)
            # A lost response on the fresh request still returns one issuance.
            self.assertEqual(new,self.service.issue(PRINCIPAL,key_request))
            self.assertEqual(2,self.count())

    def test_crl_refresh_is_automatic_and_cached_signer_checks_vault_changes(self):
        self.enrollment()
        with self.service.store.connect() as db:before=db.execute('SELECT crl_number FROM pki_authority').fetchone()[0]
        with patch('kaname.device_enrollment.instant',return_value=datetime.now(timezone.utc)+timedelta(days=8)):
            self.service.maintenance()
        with self.service.store.connect() as db:self.assertEqual(before+1,db.execute('SELECT crl_number FROM pki_authority').fetchone()[0])
        if __import__('os').name=='posix':
            with patch('kaname.device_enrollment.instant',return_value=datetime.now(timezone.utc)+timedelta(days=8)):
                self.assertTrue(self.service.status()['signer_ready'])
                keyfile=Path(self.temp.name)/'secret-store.key';keyfile.write_bytes(b'x'*32)
                self.assertFalse(self.service.status()['signer_ready'])
