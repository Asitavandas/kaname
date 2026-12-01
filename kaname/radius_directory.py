"""Live authorization provider. No UI catalog fallback or positive cache."""
from contextlib import contextmanager
import sqlite3
import threading
import time

from .directory import DirectoryError
from .directory_linux import lookup_linux_account
from .models import ValidationError, dns_name
from .radius import CurrentDirectoryAccount, DirectoryUnavailable, object_id
from .vault import VaultError


class DirectoryAdmission:
    def __init__(self, *, wait_seconds=0.5):
        self._condition = threading.Condition()
        self._active = False
        self._waiting = False
        self._wait_seconds = wait_seconds
        self.retry_after = 0.0

    @contextmanager
    def slot(self):
        with self._condition:
            if self._waiting:
                raise DirectoryUnavailable()
            if self._active:
                self._waiting = True
                try:
                    if not self._condition.wait_for(lambda: not self._active, self._wait_seconds):
                        raise DirectoryUnavailable()
                finally:
                    self._waiting = False
            self._active = True
        try:
            yield
        finally:
            with self._condition:
                self._active = False
                self._condition.notify()


class LiveDirectory:
    def __init__(self, operations, *, reader=lookup_linux_account, admission=None):
        self.operations, self.reader = operations, reader
        self.admission = admission if admission is not None else DirectoryAdmission()

    def lookup(self, domain, guid):
        with self.admission.slot():
            return self._lookup(domain, guid)

    def _lookup(self, domain, guid):
        connection = None
        try:
            object_id(guid)
            if domain != dns_name(domain):
                raise DirectoryUnavailable()
            current = self.operations.store.snapshot()
            config = current['config']
            if not config or config['ad_domain'] != domain or time.monotonic() < self.admission.retry_after:
                raise DirectoryUnavailable()
            health = self.operations.health()
            if health.get('error') == 'AD_CREDENTIALS_REJECTED':
                raise DirectoryUnavailable()
            connection = self.operations.directory_connection()
            key = {k: connection[k] for k in ('dc_fqdn', 'username', 'search_base')}
            account = self.reader(connection, config, guid)
            # Concurrent policy/config/credential changes invalidate the read.
            if self.operations.store.snapshot()['revision'] != current['revision']:
                raise DirectoryUnavailable()
            if key != {k: self.operations.directory()[k] for k in key}:
                raise DirectoryUnavailable()
            if account is not None and (type(account) is not CurrentDirectoryAccount or
                    (account.domain, account.object_guid) != (domain, guid)):
                raise DirectoryUnavailable()
            return account
        except DirectoryError as error:
            self.admission.retry_after = time.monotonic() + 10
            # Persist credential rejection across panel/adapter restarts; saving
            # corrected credentials in the existing panel clears this pause.
            if error.code == 'AD_CREDENTIALS_REJECTED':
                try:
                    self.operations.record_health(error.code, expected_revision=current['revision'])
                except Exception:
                    pass
            raise DirectoryUnavailable() from None
        except (VaultError, ValidationError, ValueError, TypeError, KeyError, OSError, sqlite3.Error):
            raise DirectoryUnavailable() from None
        finally:
            if connection is not None:
                connection['password'] = ''
