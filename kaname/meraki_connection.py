"""One explicitly configured read-only Meraki Dashboard connection."""

import json
import threading
from datetime import datetime, timezone

from .meraki import MerakiError, MerakiReadClient, meraki_resource_id
from .models import keys


SECRET = 'meraki:read-only'
SETTINGS = 'meraki_connection'


class MerakiConnection:
    def __init__(self, operations):
        self.operations = operations
        self.store = operations.store
        self.probe_lock = threading.Lock()

    def status(self):
        with self.store.connect() as db:
            db.execute('BEGIN')
            revision = db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0]
            org = self._organization(db)
            saved = db.execute('SELECT 1 FROM protected_secrets WHERE name=?', (SECRET,)).fetchone()
        return {'revision': revision, 'organization_id': org, 'credential_saved': bool(org and saved)}

    def save(self, expected, data):
        keys(data, {'organization_id', 'api_key'}, {'organization_id', 'api_key'})
        org = meraki_resource_id(data['organization_id'])
        token = data['api_key']
        MerakiReadClient(token)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            revision = self.operations._revision(db, expected)
            encrypted = self.operations.vault.seal(SECRET, token)
            self.operations._save(db, SETTINGS, {'organization_id': org})
            db.execute('INSERT OR REPLACE INTO protected_secrets VALUES (?,?)', (SECRET, encrypted))
            self.operations._audit(db, 'meraki_connection_saved', revision)
        return {'revision': revision + 1, 'organization_id': org, 'credential_saved': True}

    def clear(self, expected):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            revision = self.operations._revision(db, expected)
            db.execute('DELETE FROM runtime_settings WHERE name=?', (SETTINGS,))
            db.execute('DELETE FROM protected_secrets WHERE name=?', (SECRET,))
            self.operations._audit(db, 'meraki_connection_cleared', revision)
        return {'revision': revision + 1, 'organization_id': '', 'credential_saved': False}

    def probe(self, expected):
        if not self.probe_lock.acquire(blocking=False):
            raise MerakiError('MERAKI_PROBE_BUSY')
        try:
            with self.store.connect() as db:
                db.execute('BEGIN')
                self.operations._revision(db, expected)
                org = self._organization(db)
                row = db.execute('SELECT ciphertext FROM protected_secrets WHERE name=?', (SECRET,)).fetchone()
            if not org or row is None:
                raise MerakiError('MERAKI_CONNECTION_REQUIRED')
            token = self.operations.vault.open(SECRET, row[0])
            try:
                MerakiReadClient(token).probe_organization(org)
            except MerakiError:
                self._record_probe(expected, 'meraki_connection_test_failed')
                raise
            self._record_probe(expected, 'meraki_connection_test_passed')
            return {'reachable': True, 'checked_at': datetime.now(timezone.utc).isoformat()}
        finally:
            self.probe_lock.release()

    @staticmethod
    def _organization(db):
        row = db.execute('SELECT payload FROM runtime_settings WHERE name=?', (SETTINGS,)).fetchone()
        return json.loads(row[0])['organization_id'] if row else ''

    def _record_probe(self, expected, event):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            revision = self.operations._revision(db, expected)
            db.execute('INSERT INTO audit(event,revision) VALUES (?,?)', (event, revision))
