import http.client
import ipaddress
import json
import secrets
import ssl
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from kaname.meraki import MerakiError
from kaname.server import DevelopmentServer


PATH = '/api/network/meraki'
OLD_KEY = 'fixture-only-original-meraki-key'
NEW_KEY = 'fixture-only-rotated-meraki-key'


def tls_files(path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1)).add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = path / 'test.pem'
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private = path / 'test.key'
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return pem, private


class MerakiConnectionHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.root = Path(work)
        cls.pem, cls.key = tls_files(cls.root)
        cls.context = ssl.create_default_context(cafile=str(cls.pem))

    def start(self, secure=True, subdirectory='state'):
        token = secrets.token_hex(32)
        options = {'tls_cert': self.pem, 'tls_key': self.key} if secure else {}
        server = DevelopmentServer(self.root / subdirectory, 0, token=token, **options)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, token

    def setUp(self):
        self.server, self.token = self.start(subdirectory=self._testMethodName)

    def call(self, method, path=PATH, value=None, *, auth=None, server=None):
        server = server or self.server
        origin = f'{"https" if server.tls else "http"}://127.0.0.1:{server.server_port}'
        if auth is None:
            auth = {'Authorization': 'Bearer ' + self.token}
        connection = (http.client.HTTPSConnection('127.0.0.1', server.server_port, context=self.context, timeout=4)
                      if server.tls else http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=4))
        with closing(connection):
            connection.request(method, path, body=json.dumps(value) if value is not None else None,
                               headers={'Content-Type': 'application/json', 'Origin': origin, **auth})
            response = connection.getresponse()
            return response.status, json.loads(response.read()), response.getheader('Set-Cookie')

    def save(self, revision, api_key=OLD_KEY):
        return self.call('POST', PATH + '/save', {'expected_revision': revision,
                         'connection': {'organization_id': '1234', 'api_key': api_key}})[:2]

    def test_save_rotate_probe_remove_and_never_disclose_key(self):
        self.assertEqual(self.call('GET')[:2], (200, {'revision': 0, 'organization_id': '', 'credential_saved': False}))
        with patch('kaname.meraki_connection.MerakiReadClient.probe_organization', autospec=True) as probe:
            status, saved = self.save(0)
            self.assertEqual((status, saved), (200, {'revision': 1, 'organization_id': '1234', 'credential_saved': True}))
            probe.assert_not_called()
            self.assertEqual(self.save(0, NEW_KEY), (409, {'error': 'REVISION_CONFLICT'}))
            self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision': 0})[0], 409)
            self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision': 1, 'organization_id': '9876'})[0], 400)
            probe.assert_not_called()
            self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision': 1})[0], 200)
            first, org = probe.call_args.args
            self.assertEqual((first._bearer, org), (OLD_KEY, '1234'))
            self.assertEqual(self.save(1, NEW_KEY)[0], 200)
            self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision': 2})[0], 200)
            second, org = probe.call_args.args
            self.assertEqual((second._bearer, org), (NEW_KEY, '1234'))
        with self.server.store.connect() as db:
            ciphertext = db.execute('SELECT ciphertext FROM protected_secrets').fetchone()[0]
        self.assertTrue(ciphertext.startswith((b'AG1', b'DP1')))
        raw = self.server.store.path.read_bytes()
        for token in (OLD_KEY, NEW_KEY):
            self.assertNotIn(token.encode(), raw)
            self.assertNotIn(token, json.dumps(self.call('GET', '/api/audit')[1]))
            self.assertNotIn(token, json.dumps(self.call('GET')[1]))
        self.assertEqual(self.call('POST', PATH + '/clear', {'expected_revision': 2})[:2],
                         (200, {'revision': 3, 'organization_id': '', 'credential_saved': False}))
        self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision': 3})[:2],
                         (400, {'error': 'MERAKI_CONNECTION_REQUIRED'}))

    def test_requires_panel_permission_csrf_and_tls(self):
        self.assertEqual(self.call('GET', auth={})[0], 401)
        _, index, _ = self.call('GET', '/api/system')
        profile = next(x['id'] for x in index['profiles'] if x['mode'] == 'Admin_ReadOnly')
        reader = {'id':'', 'username':'fixture-reader', 'password':'Fixture-Reader-Only-2026',
                  'profile_id':profile, 'enabled':True}
        self.assertEqual(self.call('POST', '/api/system/users/save',
                                   {'expected_revision':index['revision'], 'user':reader})[0], 200)
        for info in (reader, {'username':'admin', 'password':'Kaname'}):
            code, _, cookie = self.call('POST', '/api/auth/login',
                {key:info[key] for key in ('username','password')}, auth={})
            self.assertEqual(code, 200)
            auth = {'Cookie': cookie.split(';', 1)[0]}
            self.assertEqual(self.call('GET', auth=auth)[0], 200)
            self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision': 0}, auth=auth)[:2],
                             (403, {'error':'CSRF_REQUIRED'}))
            if info is reader:
                auth['X-Kaname-CSRF'] = self.call('GET', '/api/auth/session', auth=auth)[1]['csrf']
                self.assertEqual(self.call('POST', PATH + '/test', {'expected_revision':0}, auth=auth)[:2],
                                 (403, {'error':'FORBIDDEN'}))
        http, token = self.start(False, 'plaintext')
        self.assertEqual(self.call('POST', PATH + '/save', {'expected_revision':0},
            auth={'Authorization':'Bearer '+token}, server=http)[:2], (403, {'error':'MERAKI_HTTPS_REQUIRED'}))

    def test_provider_authentication_error_does_not_invalidate_panel_session(self):
        self.assertEqual(self.save(0)[0], 200)
        with patch('kaname.meraki_connection.MerakiReadClient.probe_organization',
                   side_effect=MerakiError('MERAKI_UNAUTHORIZED')):
            result = self.call('POST', PATH + '/test', {'expected_revision':1})[:2]
        self.assertEqual(result, (400, {'error':'MERAKI_UNAUTHORIZED'}))
        self.assertTrue(self.call('GET')[1]['credential_saved'])
        self.assertIn('meraki_connection_test_failed', json.dumps(self.call('GET', '/api/audit')[1]))
