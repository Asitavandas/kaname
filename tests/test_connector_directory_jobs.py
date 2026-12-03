from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time
import unittest
from unittest.mock import patch
import uuid

from kaname.connector_directory_jobs import ConnectorDirectoryJobs, POLL_PATH, PREFIX, RESULT_PATH, SECTION
from kaname.connector_directory_server import ConnectorDirectoryServer, RATE_WINDOW, REQUESTS_PER_WINDOW
from kaname.radius import DirectoryUnavailable
from kaname.radius_adapter import runtime_directory
from kaname.radius_directory import LiveDirectory
from . import test_connector_jobs as proof_fixture
from . import test_connector_jobs_http as http_fixture
from . import test_connector_registry_http as registry_fixture


class ConnectorDirectoryHTTPTests(unittest.TestCase):
    setUpClass = classmethod(registry_fixture.ConnectorRegistryHTTPTests.setUpClass.__func__)
    tearDownClass = classmethod(registry_fixture.ConnectorRegistryHTTPTests.tearDownClass.__func__)
    close = registry_fixture.ConnectorRegistryHTTPTests.close
    request = registry_fixture.ConnectorRegistryHTTPTests.request
    login = registry_fixture.ConnectorRegistryHTTPTests.login
    intent = registry_fixture.ConnectorRegistryHTTPTests.intent
    prepare = registry_fixture.ConnectorRegistryHTTPTests.prepare
    peer = http_fixture.ConnectorJobHTTPTests.peer
    binding = http_fixture.ConnectorJobHTTPTests.binding

    def setUp(self):
        env = patch.dict('os.environ', {'AUTHWIRE_RADIUS_DIRECTORY_BACKEND': 'connector'})
        env.start()
        self.addCleanup(env.stop)
        with patch.object(registry_fixture, 'DevelopmentServer', ConnectorDirectoryServer):
            registry_fixture.ConnectorRegistryHTTPTests.setUp(self)
        value = self.prepare(self.intent())
        self.assertEqual(200, self.request('POST', '/api/deployment/connector/apply', value, self.headers)[0])
        self.now = int(time.time())
        self.jobs = self.server.connector_directory
        self.original_binding = self.binding()
        self.operations = self.server.operations
        self.guid = str(uuid.uuid4())
        self.domain = 'lab.example'
        self.pool = ThreadPoolExecutor()
        self.addCleanup(self.pool.shutdown)
        with self.server.store.connect() as db:
            self.operations._save(db, 'directory', {'domain': self.domain, 'dc_fqdn': 'dc01.lab.example'})
        self.assertFalse(self.operations.directory()['credentials_saved'])

    def proof(self, kind, value, **kwargs):
        return proof_fixture.ConnectorJobTests.proof(self, kind, value, changes={
            0: PREFIX + kind + '-V1',
            16: POLL_PATH if kind == 'POLL' else RESULT_PATH,
        }, **kwargs)

    def lookup(self):
        return self.pool.submit(runtime_directory(self.operations).lookup, self.domain, self.guid)

    def offer(self):
        poll = self.proof('POLL', {'operation': 'directory.account.lookup.v1'})
        status, response = self.peer(POLL_PATH, poll)
        self.assertEqual(200, status, response)
        self.assertIsNotNone(response['target'])
        self.assertEqual(403, self.peer(POLL_PATH, poll)[0])
        return response['target']

    def account(self):
        return {'domain': self.domain, 'object_guid': self.guid, 'sid': 'S-1-5-21-111-222-333-562',
                'security_group_sids': ['S-1-5-21-111-222-333-515'],
                'kind': 'computer', 'enabled': True,
                'distinguished_name': 'CN=Client,OU=Pilot,DC=lab,DC=example'}

    def result(self, target, **changes):
        return {'id': target['id'], 'lease': target['lease'],
                'status': 'ok', 'account': self.account()} | changes

    def assert_clean(self):
        with self.server.store.connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM runtime_settings WHERE name=?', (SECTION,)).fetchone())

    def test_signed_https_lookup_needs_no_saved_ldap_credentials(self):
        lookup = self.lookup()
        target = self.offer()
        self.assertEqual((self.domain, self.guid), (target['domain'], target['object_guid']))
        wrong = self.account() | {'object_guid': str(uuid.uuid4())}
        self.assertEqual(403, self.peer(RESULT_PATH, self.proof('RESULT', self.result(target, account=wrong)))[0])
        raw = self.proof('RESULT', self.result(target))
        self.assertEqual(200, self.peer(RESULT_PATH, raw)[0])
        self.assertEqual(self.guid, lookup.result(timeout=3).object_guid)
        self.assertEqual(403, self.peer(RESULT_PATH, raw)[0])
        self.assert_clean()

    def test_worker_unavailable_is_denied_and_legacy_rollback_is_explicit(self):
        lookup = self.lookup()
        target = self.offer()
        denied = self.result(target, status='unavailable', account=None)
        with patch.object(self.operations, 'directory_connection') as legacy:
            self.assertEqual(200, self.peer(RESULT_PATH, self.proof('RESULT', denied))[0])
            with self.assertRaises(DirectoryUnavailable):
                lookup.result(timeout=3)
            legacy.assert_not_called()
        with patch.dict('os.environ', {'AUTHWIRE_RADIUS_DIRECTORY_BACKEND': 'ldap'}):
            self.assertIsInstance(runtime_directory(self.operations), LiveDirectory)
        self.assert_clean()

    def test_exhausted_poll_budget_leaves_the_leased_result_available(self):
        lookup = self.lookup()
        target = self.offer()
        for _ in range(REQUESTS_PER_WINDOW - 2):
            self.assertTrue(self.server.admit_directory_request('127.0.0.1', POLL_PATH))
        poll = self.proof('POLL', {'operation': 'directory.account.lookup.v1'})
        self.assertEqual(429, self.peer(POLL_PATH, poll)[0])
        result = self.proof('RESULT', self.result(target))
        self.assertTrue(self.server.directory_gates[POLL_PATH].acquire(blocking=False))
        try:
            self.assertEqual(200, self.peer(RESULT_PATH, result)[0])
        finally:
            self.server.directory_gates[POLL_PATH].release()
        self.assertEqual(self.guid, lookup.result(timeout=3).object_guid)
        self.assert_clean()

    def test_expired_source_window_replenishes_both_budgets(self):
        source = '127.0.0.1'
        with patch('kaname.connector_directory_server.time.monotonic', return_value=100.0) as clock:
            for path in (POLL_PATH, RESULT_PATH):
                for _ in range(REQUESTS_PER_WINDOW):
                    self.assertTrue(self.server.admit_directory_request(source, path))
                self.assertFalse(self.server.admit_directory_request(source, path))
            clock.return_value += RATE_WINDOW
            for path in (POLL_PATH, RESULT_PATH):
                self.assertTrue(self.server.admit_directory_request(source, path))

    def test_received_result_can_clear_slot_during_short_database_contention(self):
        reader = ConnectorDirectoryJobs(self.operations)
        reader_started = Event()

        def hold_read_transaction():
            with self.server.store.connect() as db:
                db.execute('BEGIN')
                db.execute('SELECT revision FROM state WHERE id=1').fetchone()
                reader_started.set()
                time.sleep(0.25)

        def account_with_concurrent_reader(job, result):
            self.pool.submit(hold_read_transaction)
            if not reader_started.wait(1):
                raise RuntimeError('Database reader failed to start')
            return self.jobs._account(job, result)

        revision = self.operations.store.snapshot()['revision']
        with patch.object(reader, '_account', side_effect=account_with_concurrent_reader):
            lookup = self.pool.submit(reader.lookup, self.domain, self.guid, revision)
            target = self.offer()
            status, response = self.peer(RESULT_PATH, self.proof('RESULT', self.result(target)))
            self.assertEqual(200, status, response)
            self.assertEqual(self.guid, lookup.result(timeout=3).object_guid)
        self.assert_clean()

    def test_no_worker_means_short_timeout_and_no_stale_result(self):
        start = time.monotonic()
        with self.assertRaises(DirectoryUnavailable):
            runtime_directory(self.operations).lookup(self.domain, self.guid)
        self.assertLess(time.monotonic() - start, 4)
        self.assert_clean()

    def test_pairing_revocation_rejects_result_during_lookup(self):
        lookup = self.lookup()
        target = self.offer()
        intent = self.prepare(self.intent(operation='revoke'))
        self.assertEqual(200, self.request('POST', '/api/deployment/connector/apply', intent, self.headers)[0])
        raw = self.proof('RESULT', self.result(target), binding=self.original_binding)
        self.assertEqual(403, self.peer(RESULT_PATH, raw)[0])
        with self.assertRaises(DirectoryUnavailable):
            lookup.result(timeout=4)
        self.assert_clean()
