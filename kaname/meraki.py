"""Read-only transport for the global Meraki Dashboard API."""

import re
import ssl
import time
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urljoin, urlsplit

from .models import ValidationError, strict_json


HOST = 'api.meraki.com'
PREFIX = '/api/v1'
REQUEST_TIMEOUT = 5
READ_BUDGET = 15
MAX_BODY = 2 * 1024 * 1024
MAX_PAGES = 20
MAX_RETRIES = 2
MAX_REDIRECTS = 2
DEVICE_FIELDS = ('serial', 'name', 'model', 'productType', 'networkId', 'mac', 'lanIp', 'firmware')
PORT_FIELDS = ('portId', 'name', 'enabled', 'type', 'vlan', 'allowedVlans', 'voiceVlan', 'poeEnabled')
SSID_FIELDS = ('number', 'name', 'enabled', 'authMode', 'ipAssignmentMode', 'useVlanTagging', 'defaultVlanId', 'vlanId')


class MerakiError(Exception):
    def __init__(self, code, *, retry_after=None):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


def meraki_resource_id(value):
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise MerakiError('MERAKI_INVALID_RESOURCE')
    return value


def _retry_delay(value):
    if value:
        value = value.strip()
        if re.fullmatch(r'[0-9]+', value):
            digits = value.lstrip('0')
            return int(digits or '0') if len(digits) <= 10 else None
        try:
            until = parsedate_to_datetime(value)
            if until.tzinfo is not None:
                return max(0, until.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            pass
    return 1


def _vendor_link(value, host, target):
    if not value or len(value) > 4096 or re.search(r'[\x00-\x20\x7f]', value):
        raise MerakiError('MERAKI_INVALID_LINK')
    try:
        parts = urlsplit(urljoin(f'https://{host}{target}', value))
    except ValueError:
        raise MerakiError('MERAKI_INVALID_LINK') from None
    # The global API can redirect to a Meraki Dashboard shard. Keep the same
    # resource and never forward the bearer to an arbitrary origin.
    if (parts.scheme != 'https' or parts.fragment
            or not re.fullmatch(r'api\.meraki\.com|n[0-9]{1,6}\.meraki\.com', parts.netloc)
            or parts.path != urlsplit(target).path):
        raise MerakiError('MERAKI_INVALID_LINK')
    path = parts.path + ('?' + parts.query if parts.query else '')
    return parts.netloc, path


def _inventory_fields(items, fields):
    # Some read endpoints include credentials such as the SSID passphrase.
    allowed_types = (str, int, bool, type(None))
    return [
        {key: item[key] for key in fields if key in item and type(item[key]) in allowed_types}
        for item in items
    ]


class MerakiReadClient:
    def __init__(self, bearer):
        if type(bearer) is not str or not re.fullmatch(r'[A-Za-z0-9._~+/-]{1,4096}={0,4}', bearer):
            raise MerakiError('MERAKI_INVALID_CREDENTIAL')
        self._bearer = bearer

    def organization_devices(self, organization_id):
        target = self._organization_target(organization_id)
        deadline = time.monotonic() + READ_BUDGET
        host = HOST
        devices = []
        visited = set()
        for _ in range(MAX_PAGES):
            if (host, target) in visited:
                raise MerakiError('MERAKI_INVALID_LINK')
            visited.add((host, target))
            items, links, host = self._get(host, target, deadline)
            devices.extend(_inventory_fields(items, DEVICE_FIELDS))
            next_pages = re.findall(r'<([^<>]+)>\s*;\s*rel="?next"?(?=\s*(?:[,;]|$))', links)
            if not next_pages:
                return devices
            if len(next_pages) != 1:
                raise MerakiError('MERAKI_INVALID_LINK')
            host, target = _vendor_link(next_pages[0], host, target)
        raise MerakiError('MERAKI_PAGE_LIMIT')

    def probe_organization(self, organization_id):
        target = self._organization_target(organization_id)
        self._get(HOST, target, time.monotonic() + READ_BUDGET)

    @staticmethod
    def _organization_target(organization_id):
        return f'{PREFIX}/organizations/{meraki_resource_id(organization_id)}/devices?perPage=100'

    def switch_ports(self, serial):
        target = f'{PREFIX}/devices/{meraki_resource_id(serial)}/switch/ports'
        items, _, _ = self._get(HOST, target, time.monotonic() + READ_BUDGET)
        return _inventory_fields(items, PORT_FIELDS)

    def wireless_ssids(self, network_id):
        target = f'{PREFIX}/networks/{meraki_resource_id(network_id)}/wireless/ssids'
        items, _, _ = self._get(HOST, target, time.monotonic() + READ_BUDGET)
        return _inventory_fields(items, SSID_FIELDS)

    def _get(self, host, target, deadline):
        retries = redirects = 0
        headers = {'Authorization': 'Bearer ' + self._bearer, 'Accept': 'application/json'}
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MerakiError('MERAKI_TIMEOUT')
            conn = HTTPSConnection(host, timeout=min(REQUEST_TIMEOUT, remaining))
            try:
                conn.request('GET', target, headers=headers)
                with conn.getresponse() as reply:
                    status = reply.status
                    if status == 200:
                        return self._items(reply, deadline), reply.getheader('Link', ''), host
                    location = reply.getheader('Location')
                    retry_after = reply.getheader('Retry-After')
            except TimeoutError:
                raise MerakiError('MERAKI_TIMEOUT') from None
            except ssl.SSLCertVerificationError:
                raise MerakiError('MERAKI_TLS_VERIFICATION_FAILED') from None
            except (OSError, HTTPException):
                raise MerakiError('MERAKI_UNAVAILABLE') from None
            finally:
                conn.close()

            if status in (301, 302, 303, 307, 308):
                next_host, next_target = _vendor_link(location, host, target)
                if next_target != target or next_host == host or redirects >= MAX_REDIRECTS:
                    raise MerakiError('MERAKI_INVALID_LINK')
                host = next_host
                redirects += 1
                continue
            if status == 429:
                delay = _retry_delay(retry_after)
                if delay is None or retries >= MAX_RETRIES or delay >= deadline - time.monotonic():
                    raise MerakiError('MERAKI_RATE_LIMITED', retry_after=delay)
                retries += 1
                time.sleep(delay)
                continue
            code = {401: 'MERAKI_UNAUTHORIZED', 403: 'MERAKI_FORBIDDEN', 404: 'MERAKI_NOT_FOUND'}.get(status)
            raise MerakiError(code or ('MERAKI_UNAVAILABLE' if status >= 500 else 'MERAKI_INVALID_RESPONSE'))

    @staticmethod
    def _items(reply, deadline):
        if reply.getheader('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise MerakiError('MERAKI_INVALID_RESPONSE')
        data = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise MerakiError('MERAKI_TIMEOUT')
            chunk = reply.read1(min(65536, MAX_BODY + 1 - len(data)))
            if not chunk:
                if reply.length not in (0, None):
                    raise MerakiError('MERAKI_UNAVAILABLE')
                break
            data.extend(chunk)
            if len(data) > MAX_BODY:
                raise MerakiError('MERAKI_RESPONSE_TOO_LARGE')
        try:
            items = strict_json(data)
        except ValidationError:
            raise MerakiError('MERAKI_INVALID_RESPONSE') from None
        if type(items) is not list or any(type(item) is not dict for item in items):
            raise MerakiError('MERAKI_INVALID_RESPONSE')
        return items
