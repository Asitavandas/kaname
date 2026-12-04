import http.client
import io
import json
import ssl
import unittest
from email.utils import formatdate
from unittest.mock import patch

from kaname.meraki import MerakiError, MerakiReadClient


class _ResponseSocket:
    def __init__(self, data):
        self.data = data

    def makefile(self, *args, **kwargs):
        return io.BytesIO(self.data)


def reply(status=200, data=None, body=None, **headers):
    if body is None:
        body = json.dumps([] if data is None else data).encode()
    headers = {'Content-Type': 'application/json', 'Content-Length': str(len(body)), **headers}
    head = ''.join(f'{name}: {value}\r\n' for name, value in headers.items())
    return f'HTTP/1.1 {status} Fixture\r\n{head}\r\n'.encode() + body


class MerakiReadTest(unittest.TestCase):
    bearer = 'fixture-credential'

    def setUp(self):
        self.client = MerakiReadClient(self.bearer)
        self.replies = []
        self.requests = []
        self.open = 0
        patcher = patch('kaname.meraki.HTTPSConnection', side_effect=self.connect)
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self, host, *, timeout):
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 5)
        fixture = self
        self.open += 1

        class Connection:
            def request(self, method, path, *, headers):
                fixture.requests.append((host, method, path, headers))

            def getresponse(self):
                result = fixture.replies.pop(0)
                if isinstance(result, Exception):
                    raise result
                response = http.client.HTTPResponse(_ResponseSocket(result))
                response.begin()
                return response

            def close(self):
                fixture.open -= 1

        return Connection()

    def assert_code(self, code, action):
        with self.assertRaises(MerakiError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(self.bearer, str(caught.exception))
        self.assertEqual(self.open, 0)
        return caught.exception

    def test_switch_ports_and_ssids_use_get(self):
        self.replies.extend([reply(data=[{'portId': '1', 'vlan': 110}]), reply(data=[{'number': 0}])])
        self.assertEqual(self.client.switch_ports('Q000-TEST-ONLY')[0]['vlan'], 110)
        self.assertEqual(self.client.wireless_ssids('L_10')[0]['number'], 0)
        self.assertEqual([(host, method, path) for host, method, path, _ in self.requests], [
            ('api.meraki.com', 'GET', '/api/v1/devices/Q000-TEST-ONLY/switch/ports'),
            ('api.meraki.com', 'GET', '/api/v1/networks/L_10/wireless/ssids'),
        ])
        self.assertEqual(self.requests[0][3]['Authorization'], 'Bearer ' + self.bearer)
        self.assertEqual(self.open, 0)

    def test_inventory_follows_vendor_shard_and_paginates(self):
        start = '/api/v1/organizations/100/devices?perPage=100'
        next_page = start + '&startingAfter=fixture-page-marker'
        self.replies.extend([
            reply(307, Location='https://n123.meraki.com' + start),
            reply(data=[{'serial': 'first'}], Link=f'<{start}>; rel=first, <{next_page}>; rel="next"'),
            reply(data=[{'serial': 'second'}]),
        ])
        self.assertEqual(self.client.organization_devices('100'), [{'serial': 'first'}, {'serial': 'second'}])
        self.assertEqual([entry[0] for entry in self.requests], ['api.meraki.com', 'n123.meraki.com', 'n123.meraki.com'])
        self.assertEqual(self.requests[-1][2], next_page)

    def test_link_boundary_and_repeat_do_not_trigger_another_request(self):
        target = '/api/v1/organizations/100/devices?perPage=100'
        for single in (
            reply(302, Location='https://n123.meraki.com.example' + target),
            reply(302, Location='https://person@n123.meraki.com' + target),
            reply(302, Location='https://n123.meraki.com:8443' + target),
            reply(302, Location='http://n123.meraki.com' + target),
            reply(302, Location='https://n123.meraki.com' + target.replace('/100/', '/200/')),
            reply(Link=f'<{target}>; rel=next'),
        ):
            self.requests.clear()
            self.replies[:] = [single]
            self.assert_code('MERAKI_INVALID_LINK', lambda: self.client.organization_devices('100'))
            self.assertEqual(len(self.requests), 1)

    def test_retry_after_delay_is_observed_before_the_next_get(self):
        self.replies.extend([reply(429, **{'Retry-After': '2'}), reply(data=[{'portId': '1'}])])
        with patch('kaname.meraki.time.sleep') as sleep:
            self.assertEqual(len(self.client.switch_ports('Q000-TEST-ONLY')), 1)
        sleep.assert_called_once_with(2)
        self.assertEqual(len(self.requests), 2)

    def test_retry_after_date_is_respected(self):
        now = 1_700_000_000
        self.replies.extend([reply(429, **{'Retry-After': formatdate(now + 4, usegmt=True)}), reply()])
        with patch('kaname.meraki.time.time', return_value=now), patch('kaname.meraki.time.sleep') as sleep:
            self.assertEqual(self.client.wireless_ssids('L_10'), [])
        sleep.assert_called_once_with(4)

    def test_retry_never_sleeps_past_budget_or_repeats_forever(self):
        for header, expected in (('120', 120), ('9' * 25, None)):
            with self.subTest(header=header), patch('kaname.meraki.time.sleep') as sleep:
                self.replies[:] = [reply(429, **{'Retry-After': header})]
                error = self.assert_code('MERAKI_RATE_LIMITED', lambda: self.client.wireless_ssids('L_10'))
                self.assertEqual(error.retry_after, expected)
                sleep.assert_not_called()
        self.requests.clear()
        self.replies[:] = [reply(429)] * 3
        with patch('kaname.meraki.time.sleep') as sleep:
            self.assert_code('MERAKI_RATE_LIMITED', lambda: self.client.wireless_ssids('L_10'))
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(len(self.requests), 3)

    def test_credentials_permissions_and_outages_are_distinguished(self):
        secret_detail = {'errors': ['a vendor message that must not be surfaced ' + self.bearer]}
        scenarios = [
            (reply(401, data=secret_detail), 'MERAKI_UNAUTHORIZED'),
            (reply(403, data=secret_detail), 'MERAKI_FORBIDDEN'),
            (reply(503, data=secret_detail), 'MERAKI_UNAVAILABLE'),
            (ConnectionResetError(self.bearer), 'MERAKI_UNAVAILABLE'),
            (TimeoutError(self.bearer), 'MERAKI_TIMEOUT'),
            (ssl.SSLCertVerificationError(self.bearer), 'MERAKI_TLS_VERIFICATION_FAILED'),
        ]
        for response, code in scenarios:
            with self.subTest(code=code):
                self.replies[:] = [response]
                self.requests.clear()
                self.assert_code(code, lambda: self.client.switch_ports('Q000-TEST-ONLY'))
                self.assertEqual(len(self.requests), 1)
        self.requests.clear()
        self.assert_code('MERAKI_INVALID_CREDENTIAL', lambda: MerakiReadClient('token\r\nHeader: value'))
        self.assert_code('MERAKI_INVALID_RESOURCE', lambda: self.client.switch_ports('../outside'))
        self.assertEqual(self.requests, [])

    def test_rejects_truncated_or_unexpected_body(self):
        cases = [
            (reply(body=b'[]', **{'Content-Length': '12'}), 'MERAKI_UNAVAILABLE'),
            (reply(body=b'[{"vlan":1,"vlan":2}]'), 'MERAKI_INVALID_RESPONSE'),
            (reply(data={'error': 'shape'}), 'MERAKI_INVALID_RESPONSE'),
            (reply(body=b'[]', **{'Content-Type': 'text/html'}), 'MERAKI_INVALID_RESPONSE'),
        ]
        for response, code in cases:
            with self.subTest(code=code):
                self.replies[:] = [response]
                self.assert_code(code, lambda: self.client.wireless_ssids('L_10'))
        self.replies[:] = [reply(body=b'[    ]')]
        with patch('kaname.meraki.MAX_BODY', 4):
            self.assert_code('MERAKI_RESPONSE_TOO_LARGE', lambda: self.client.wireless_ssids('L_10'))

    def test_vendor_credentials_and_unneeded_nested_data_are_omitted(self):
        self.replies.append(reply(data=[{
            'number': 0, 'name': 'pilot', 'vlanId': 140, 'enabled': False, 'psk': 'fixture-passphrase',
            'radiusServers': [{'secret': 'fixture-radius-secret'}], 'authMode': {'secret': 'fixture-shape'},
        }]))
        self.assertEqual(self.client.wireless_ssids('L_10'), [
            {'number': 0, 'name': 'pilot', 'enabled': False, 'vlanId': 140},
        ])
