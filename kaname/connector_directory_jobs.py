"""Bounded read-only bridge from RADIUS to the paired Windows Connector."""
import json
import secrets
import threading
import time
import uuid

from .connector_jobs import ConnectorJobs, guid, require, scope_id, verify_job_proof
from .connector_registry import ConnectorRegistry, decode_binding
from .directory_linux import decode_account_response
from .models import dns_name, strict_json
from .radius import DirectoryUnavailable


POLL_PATH = '/api/connector/v1/directory/poll'
RESULT_PATH = '/api/connector/v1/directory/result'
PREFIX = 'AUTHWIRE-DIRECTORY-JOB-'
SECTION = 'windows_connector_live_lookup'
LOOKUP_SECONDS = 3
POLL_SECONDS = 2.5
PROOF_LIMIT = 32768


class ConnectorDirectoryJobs(ConnectorJobs):
    def __init__(self, operations, web_certificate=b''):
        super().__init__(ConnectorRegistry(operations, web_certificate))
        self.poll_lock = threading.Lock()
        self.polls = {}

    def _read(self, db):
        row = db.execute('SELECT payload FROM runtime_settings WHERE name=?', (SECTION,)).fetchone()
        return strict_json(row[0]) if row else None

    def _current_scope(self, db, domain):
        record = self.registry._read(db)
        require(record and record['state'] == 'paired' and record['domain'] == domain)
        return scope_id(decode_binding(record['binding']))

    @staticmethod
    def _revision(db):
        return db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0]

    @staticmethod
    def _live(job):
        return job is not None and 0 < job['deadline_ms'] - time.time_ns() // 1_000_000 <= LOOKUP_SECONDS * 1000

    @staticmethod
    def _account(job, result):
        data = {'domain': job['domain'], 'dc_fqdn': job['dc_fqdn'], 'account': result['account']}
        return decode_account_response(json.dumps(data).encode(), 0, data, job['object_guid'])

    def _clear(self, identity, deadline):
        # Cleanup may wait on a reader when committing its write. Use the
        # remaining lookup budget so a short reader cannot strand the slot.
        def set_wait(db):
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            db.execute(f'PRAGMA busy_timeout={remaining_ms}')

        with self.store.connect() as db:
            set_wait(db)
            db.execute('BEGIN IMMEDIATE')
            job = self._read(db)
            if job and job['id'] == identity:
                db.execute('DELETE FROM runtime_settings WHERE name=?', (SECTION,))
            set_wait(db)
        if time.monotonic() >= deadline:
            raise DirectoryUnavailable()

    def lookup(self, domain, object_guid, revision):
        identity = str(uuid.uuid4())
        dc = dns_name(self.ops.directory()['dc_fqdn'])
        require(dc.endswith('.' + domain) and guid(object_guid))
        deadline = time.monotonic() + LOOKUP_SECONDS
        queued = False
        try:
            with self.store.connect() as db:
                db.execute('PRAGMA busy_timeout=100')
                db.execute('BEGIN IMMEDIATE')
                require(self._revision(db) == revision and not self._live(self._read(db)))
                scope = self._current_scope(db, domain)
                self.ops._save(db, SECTION, {
                    'id': identity, 'scope': scope, 'domain': domain, 'dc_fqdn': dc,
                    'object_guid': object_guid, 'revision': revision,
                    'deadline_ms': time.time_ns() // 1_000_000 + LOOKUP_SECONDS * 1000,
                    'lease': '', 'result': None,
                })
            queued = True
            while time.monotonic() < deadline:
                with self.store.connect() as db:
                    db.execute('PRAGMA busy_timeout=100')
                    db.execute('BEGIN')
                    job = self._read(db)
                    if not self._live(job) or job['id'] != identity:
                        break
                    if job['result'] is not None:
                        require(self._revision(db) == revision and self._current_scope(db, domain) == scope)
                        if time.monotonic() >= deadline or job['result']['status'] == 'unavailable':
                            break
                        return self._account(job, job['result'])
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
            raise DirectoryUnavailable()
        finally:
            if queued:
                self._clear(identity, deadline)

    def _proof(self, raw, binding, kind):
        return verify_job_proof(raw, binding, kind, self.clock, prefix=PREFIX,
                                poll_path=POLL_PATH, result_path=RESULT_PATH,
                                payload_limit=21000, envelope_limit=PROOF_LIMIT)

    def poll(self, raw):
        with self.store.connect() as db:
            db.execute('PRAGMA busy_timeout=100')
            db.execute('BEGIN')
            binding = self._binding(db)
            request, proof, expires, body = self._proof(raw, binding, 'POLL')
        require(body == {'operation': 'directory.account.lookup.v1'})
        with self.poll_lock:
            now = int(self.clock())
            self.polls = {key: until for key, until in self.polls.items() if now < until}
            require(now < expires and proof not in self.polls and len(self.polls) < 128)
            self.polls[proof] = expires
        scope = scope_id(binding)
        deadline = time.monotonic() + POLL_SECONDS
        while time.monotonic() < deadline:
            with self.store.connect() as db:
                db.execute('PRAGMA busy_timeout=100')
                db.execute('BEGIN')
                job = self._read(db)
                ready = self._live(job) and not job['lease'] and job['scope'] == scope
            if ready:
                with self.store.connect() as db:
                    db.execute('PRAGMA busy_timeout=100')
                    db.execute('BEGIN IMMEDIATE')
                    job = self._read(db)
                    if (self._live(job) and not job['lease'] and job['scope'] == scope and
                            self._revision(db) == job['revision']):
                        require(scope_id(self._binding(db)) == scope and int(self.clock()) < expires)
                        job['lease'] = secrets.token_hex(32)
                        self.ops._save(db, SECTION, job)
                        target = {k: job[k] for k in ('id', 'lease', 'domain', 'dc_fqdn', 'object_guid', 'deadline_ms')}
                        return {'request_id': request, 'target': target}
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        return {'request_id': request, 'target': None}

    def complete(self, raw):
        with self.store.connect() as db:
            db.execute('PRAGMA busy_timeout=100')
            db.execute('BEGIN IMMEDIATE')
            binding = self._binding(db)
            request, _, _, value = self._proof(raw, binding, 'RESULT')
            job = self._read(db)
            require(self._live(job) and job['scope'] == scope_id(binding) and job['lease'] and
                    job['result'] is None and self._revision(db) == job['revision'])
            require(set(value) == {'id', 'lease', 'status', 'account'} and
                    value['id'] == job['id'] and value['lease'] == job['lease'] and
                    value['status'] in ('ok', 'unavailable'))
            if value['status'] == 'ok':
                account = self._account(job, value)
                require(account is None or account.sid.rsplit('-', 1)[0] == binding.service_sid.rsplit('-', 1)[0])
            else:
                require(value['account'] is None)
            require(self._live(job))
            self.ops._save(db, SECTION, job | {'result': value})
            return {'request_id': request, 'accepted': True}
