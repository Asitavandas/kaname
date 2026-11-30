"""Filesystem write authorization ledger and bounded no-job probe.

The administrator review API enforces both existing write permissions and
session/Origin/CSRF checks; HTTP create is closed. Actor UUIDs and ack are not auth.
Peer possession proofs do not attest to filesystem effects. This ledger never
enables GPO activation and never re-leases an uncertain write.
"""
import base64
import copy
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .connector_jobs import (ConnectorJobs, JobError, require, guid, HEX,
                             scope_id, sha, LIFETIME, LIMIT, verify_job_proof)
from .connector_registry import digest, RegistryError
from .deployment_candidates import CandidateError
from .models import keys, strict_json
from .staging_preview_jobs import (StagingPreviewJobs, preview_valid,
                                  preview_hash, target_valid as scope_target_valid)

SECTION = 'windows_staging_write_jobs'
STAGE = 'combined.filesystem.stage.v1'
ROLLBACK = 'combined.filesystem.rollback.v1'
CAPABILITY = 'combined.filesystem.write.v1'
POLL_PATH = '/api/connector/v1/staging-write/poll'
CLAIM_PATH = '/api/connector/v1/staging-write/claim'
RESULT_PATH = '/api/connector/v1/staging-write/result'
ACK = {STAGE: 'create_owned_version_directory', ROLLBACK: 'delete_owned_version_directory'}
CLAIM_LIFETIME = 30
RESULT_GRACE = 300
REFUSALS = {'CONTENT_REJECTED', 'SCOPE_CHANGED', 'PREVIEW_EXPIRED',
            'PREFLIGHT_FAILED', 'WRITER_UNAVAILABLE'}
REVIEW_REASONS = {'IO_FAILURE', 'JOURNAL_FAILURE', 'DRIFT', 'WORKER_INTERRUPTED',
                  'OUTCOME_UNKNOWN', 'POSTCHECK_FAILED'}
RELEASE_APPROVAL = 'approve_refused_stage_lock_release'
CONSUMED_RELEASE_APPROVAL = 'approve_consumed_stage_lock_release'
RELEASE_ACK = {
    RELEASE_APPROVAL: 'record_stage_lock_release_approval',
    CONSUMED_RELEASE_APPROVAL: 'record_consumed_stage_lock_release_approval',
}
RECOVERY_FRAME = 'AUTHWIRE-CONSUMED-STAGE-RECOVERY-EVIDENCE-V1'
CLOSURE_FRAME = 'AUTHWIRE-CONSUMED-STAGE-CLOSURE-V1'
EMPTY_RECOVERY_FORMAT = 'AuthWireEmptyStageRecoveryEvidenceV1'
EMPTY_RECOVERY_FRAME = 'AUTHWIRE-EMPTY-STAGE-RECOVERY-EVIDENCE-V1'
EMPTY_CLOSURE_FORMAT = 'AuthWireEmptyStageClosureV1'
EMPTY_CLOSURE_FRAME = 'AUTHWIRE-EMPTY-STAGE-CLOSURE-V1'
EMPTY_RECOVERY_HASHES = {'engine_intent_sha256', 'empty_cleanup_receipt_sha256', 'destination_row_sha256'}
EMPTY_RECOVERY_ASSERTIONS = {'child_exit_confirmed', 'engine_intent_retained', 'empty_destination_removed', 'destination_absent'}
INTENT_RECOVERY_FORMAT = 'AuthWireStageIntentRecoveryEvidenceV1'
INTENT_RECOVERY_FRAME = 'AUTHWIRE-STAGE-INTENT-RECOVERY-EVIDENCE-V1'
INTENT_CLOSURE_FORMAT = 'AuthWireStageIntentClosureV1'
INTENT_CLOSURE_FRAME = 'AUTHWIRE-STAGE-INTENT-CLOSURE-V1'
INTENT_RECOVERY_HASHES = {'filesystem_intent_sha256', 'stage_launch_sha256', 'stage_child_sha256',
                          'stage_entered_sha256', 'stage_preflight_sha256', 'execution_review_sha256'}
INTENT_RECOVERY_ASSERTIONS = {'child_exit_confirmed', 'engine_journal_absent', 'destination_absent'}
RECOVERY_HASH_FIELDS = {'scope_sha256', 'intent_sha256', 'result_body_sha256',
                        'accepted_ack_sha256', 'completion_sha256', 'grant_consumed_sha256',
                        'lock_sha256', 'approved_preview_sha256', 'observed_preview_sha256',
                        'baseline_inventory_sha256'}
RECOVERY_TIMES = {'grant_expires_at', 'observed_at', 'expires_at'}


def is_hash(value):
    return type(value) is str and bool(HEX.fullmatch(value))


def target_valid(t, operation):
    names = {'scope_target', 'preview_record', 'preview_job_id',
             'preview_result_sha256', 'writer_release_id', 'stage_receipt'}
    if not (type(t) is dict and set(t) == names and scope_target_valid(t['scope_target']) and
            guid(t['preview_job_id']) and guid(t['writer_release_id']) and
            is_hash(t['preview_result_sha256'])):
        return False
    p = t['preview_record']
    if not (type(p) is dict and set(p) == {'Preview', 'PreviewSha256'} and
            preview_valid(p['Preview'], t['scope_target']) and
            p['PreviewSha256'] == preview_hash(p['Preview'])):
        return False
    r = t['stage_receipt']
    if operation == STAGE:
        return r is None
    return (operation == ROLLBACK and type(r) is dict and
            set(r) == {'stage_job_id', 'complete_journal_sha256', 'staged_tree_sha256'} and
            guid(r['stage_job_id']) and is_hash(r['complete_journal_sha256']) and
            is_hash(r['staged_tree_sha256']))


def intent_id(scope, identity, operation, target):
    return sha(('AuthWireStagingWriteIntentV1\n' + scope + '\n' + identity + '\n' +
                operation + '\n' + digest(target) + '\n').encode('ascii'))


class StagingWriteJobs(ConnectorJobs):
    """Trusted-caller ledger with an optional loopback transport probe."""
    def __init__(self, candidates, *, pilot_gpo_id=None, **kwargs):
        if pilot_gpo_id is not None and not guid(pilot_gpo_id):
            raise ValueError('Pilot GPO must be a canonical UUID')
        super().__init__(candidates.registry, **kwargs)
        self.pilot_gpo_id = pilot_gpo_id
        self.candidates = candidates
        self.previews = StagingPreviewJobs(candidates, wall_clock=self.clock)

    def _in_pilot(self, target):
        pilot = getattr(self, 'pilot_gpo_id', None)
        return pilot is None or target['scope_target']['gpo_id'] == pilot

    def _proof(self, raw, binding, kind):
        require(kind in {'POLL', 'CLAIM', 'RESULT'})
        return verify_job_proof(raw, binding, kind, self.clock,
            prefix='AUTHWIRE-STAGING-WRITE-JOB-', poll_path=POLL_PATH,
            result_path=CLAIM_PATH if kind == 'CLAIM' else RESULT_PATH)

    @staticmethod
    def _result_valid(v, j):
        names = {'job_id', 'lease_id', 'intent_sha256', 'target_sha256', 'release_id',
                 'authorization_id', 'checked_at', 'outcome', 'reason',
                 'journal_sha256', 'tree_sha256', 'filesystem_effects'}
        if not (type(v) is dict and set(v) == names and v['job_id'] == j['id'] and
                v['lease_id'] == j['lease_id'] and v['intent_sha256'] == j['intent_sha256'] and
                v['target_sha256'] == digest(j['target']) and
                v['release_id'] == j['target']['writer_release_id'] and
                type(v['checked_at']) is int):
            return False
        if not j['authorization_id']:
            return (v['authorization_id'] == '' and v['outcome'] == 'refused_before_authorization' and
                    type(v['reason']) is str and v['reason'] in REFUSALS and
                    j['created'] <= v['checked_at'] <= j['lease_until'] and
                    v['journal_sha256'] == v['tree_sha256'] == '' and v['filesystem_effects'] == 'none')
        if not (v['authorization_id'] == j['authorization_id'] and
                j['authorized_at'] <= v['checked_at']):
            return False
        if v['outcome'] == 'requires_review':
            return (type(v['reason']) is str and v['reason'] in REVIEW_REASONS and
                    v['checked_at'] <= j['deadline'] + RESULT_GRACE and
                    v['filesystem_effects'] == 'unconfirmed' and
                    all(x == '' or is_hash(x) for x in (v['journal_sha256'], v['tree_sha256'])))
        if not (v['checked_at'] <= j['authorized_until'] and v['reason'] == 'OK' and
                is_hash(v['journal_sha256']) and is_hash(v['tree_sha256'])):
            return False
        if j['operation'] == STAGE:
            return v['outcome'] == 'staged' and v['filesystem_effects'] == 'created_owned_directory'
        return (v['outcome'] == 'rolled_back' and v['filesystem_effects'] == 'removed_owned_directory' and
                v['tree_sha256'] == j['target']['stage_receipt']['staged_tree_sha256'])

    def _read(self, db):
        row = db.execute('SELECT payload FROM runtime_settings WHERE name=?', (SECTION,)).fetchone()
        if row is None:
            return {'format': 1, 'jobs': [], 'polls': [], 'last_poll': None}
        try:
            require(type(row[0]) is str and len(row[0]) <= 1048576)
            v = strict_json(row[0]); keys(v, {'format', 'jobs', 'polls', 'last_poll'},
                                        {'format', 'jobs', 'polls', 'last_poll'})
            require(type(v['format']) is int and v['format'] == 1 and
                    type(v['jobs']) is list and len(v['jobs']) <= LIMIT and
                    type(v['polls']) is list and len(v['polls']) <= 128)
            ids = set()
            names = {'id', 'operation', 'actor', 'scope', 'created', 'deadline', 'lease_id',
                     'lease_until', 'state', 'intent_sha256', 'creation_sha256', 'approval_sha256',
                     'target', 'authorized_at', 'authorized_until', 'authorization_id',
                     'claim_sha256', 'result'}
            for j in v['jobs']:
                keys(j, names | {'closure'}, names)
                require(guid(j['id']) and j['id'] not in ids and guid(j['actor'])); ids.add(j['id'])
                require(j['operation'] in ACK and target_valid(j['target'], j['operation']) and
                        j['state'] in {'queued', 'leased', 'authorized', 'completed', 'requires_review'})
                require(all(is_hash(j[n]) for n in ('scope', 'intent_sha256', 'creation_sha256', 'approval_sha256')))
                require(j['intent_sha256'] == intent_id(j['scope'], j['id'], j['operation'], j['target']))
                require(all(type(j[n]) is int and 0 < j[n] < 2**40 for n in ('created', 'deadline')) and
                        0 < j['deadline'] - j['created'] <= LIFETIME)
                if j['operation'] == STAGE:
                    p = j['target']['preview_record']['Preview']
                    require(p['checked_at'] <= j['created'] < p['expires_at'] and j['deadline'] == p['expires_at'])
                else:
                    require(j['deadline'] == j['created'] + LIFETIME)
                if j['state'] == 'queued':
                    require(j['lease_id'] == '' and type(j['lease_until']) is int and j['lease_until'] == 0)
                else:
                    require(is_hash(j['lease_id']) and type(j['lease_until']) is int and
                            j['created'] < j['lease_until'] <= j['deadline'])
                if not j['authorization_id']:
                    require(type(j['authorized_at']) is int and j['authorized_at'] == 0 and
                            type(j['authorized_until']) is int and j['authorized_until'] == 0 and
                            j['authorization_id'] == j['claim_sha256'] == '' and
                            j['state'] in {'queued', 'leased', 'completed'})
                else:
                    require(is_hash(j['authorization_id']) and is_hash(j['claim_sha256']) and
                            all(type(j[n]) is int for n in ('authorized_at', 'authorized_until')) and
                            j['created'] <= j['authorized_at'] < j['authorized_until'] <= j['lease_until'] and
                            j['authorized_until'] - j['authorized_at'] <= CLAIM_LIFETIME and
                            j['state'] in {'authorized', 'completed', 'requires_review'})
                if j['state'] in {'completed', 'requires_review'}:
                    require(self._result_valid(j['result'], j) and
                            (j['state'] == 'requires_review') == (j['result']['outcome'] == 'requires_review'))
                else:
                    require(j['result'] is None)
                if 'closure' in j:
                    self._validate_saved_closure(db, j)
            poll_ids = set()
            for p in v['polls']:
                keys(p, {'id', 'until'}, {'id', 'until'})
                require(is_hash(p['id']) and p['id'] not in poll_ids and type(p['until']) is int and 0 < p['until'] < 2**40)
                poll_ids.add(p['id'])
            p = v['last_poll']
            if p is not None:
                keys(p, {'scope', 'at', 'release_id'}, {'scope', 'at', 'release_id'})
                require(is_hash(p['scope']) and type(p['at']) is int and 0 < p['at'] < 2**40 and guid(p['release_id']))
            return v
        except (ValueError, TypeError, KeyError, AttributeError):
            raise JobError('STAGING_WRITE_STORE_INVALID') from None

    def _state(self, j, scope, now):
        if 'closure' in j:
            if j['closure']['request']['approval']['consumed_stage_proof']['Body']['format'] == EMPTY_RECOVERY_FORMAT:
                return 'closed_after_empty_stage_cleanup'
            return ('closed_without_engine_journal' if j['closure']['request']['approval']
                    ['consumed_stage_proof']['Body']['format'] == INTENT_RECOVERY_FORMAT
                    else 'closed_without_filesystem_intent')
        # An issued write never becomes a harmless expired/obsolete read job.
        if j['state'] == 'requires_review':
            return 'requires_review'
        if j['state'] == 'authorized':
            return 'authorized' if j['scope'] == scope and j['authorized_at'] <= now < j['authorized_until'] else 'requires_review'
        if j['state'] == 'completed':
            return 'completed'
        if j['scope'] != scope:
            return 'obsolete'
        if now < j['created'] or now >= (j['lease_until'] if j['state'] == 'leased' else j['deadline']):
            return 'expired'
        return j['state']

    def _stage_target(self, db, identity, release):
        scope = scope_id(self._binding(db)); target = self.previews._target(db, identity)
        latest = next((j for j in reversed(self.previews._read(db)['jobs']) if
                       j['scope'] == scope and j['target'] == target and j['state'] == 'completed'), None)
        require(latest and latest['result']['outcome'] == 'staging_preview_verified', 'STAGING_WRITE_PREVIEW_REQUIRED')
        r = latest['result']; p = r['preview']; now = int(self.clock())
        require(p['checked_at'] <= now < p['expires_at'], 'STAGING_WRITE_PREVIEW_EXPIRED')
        return {'scope_target': target, 'preview_record': {'Preview': p, 'PreviewSha256': r['preview_sha256']},
                'preview_job_id': latest['id'],
                'preview_result_sha256': digest({'job_id': latest['id'], 'intent_sha256': latest['intent_sha256'], 'result': r}),
                'writer_release_id': release, 'stage_receipt': None}

    def _rollback_target(self, db, ledger, identity, stage_id, release):
        scope = scope_id(self._binding(db))
        old = next((j for j in ledger['jobs'] if j['id'] == stage_id), None)
        require(old and old['operation'] == STAGE and old['scope'] == scope and old['state'] == 'completed' and
                old['result']['outcome'] == 'staged' and old['target']['scope_target']['candidate_id'] == identity,
                'STAGING_ROLLBACK_RECEIPT_REQUIRED')
        require(not any(j['operation'] == ROLLBACK and j['state'] == 'completed' and
                j['result']['outcome'] == 'rolled_back' and j['target']['stage_receipt']['stage_job_id'] == stage_id
                for j in ledger['jobs']), 'STAGING_ALREADY_ROLLED_BACK')
        require(self.previews._target(db, identity) == old['target']['scope_target'], 'STAGING_WRITE_TARGET_CHANGED')
        target = copy.deepcopy(old['target']); target['writer_release_id'] = release
        target['stage_receipt'] = {'stage_job_id': stage_id,
            'complete_journal_sha256': old['result']['journal_sha256'],
            'staged_tree_sha256': old['result']['tree_sha256']}
        return target

    def _current(self, db, ledger, j):
        if not self._in_pilot(j['target']):
            return False
        try:
            identity = j['target']['scope_target']['candidate_id']
            expected = (self._stage_target(db, identity, j['target']['writer_release_id']) if j['operation'] == STAGE
                        else self._rollback_target(db, ledger, identity,
                             j['target']['stage_receipt']['stage_job_id'], j['target']['writer_release_id']))
            return expected == j['target']
        except (JobError, CandidateError, RegistryError) as error:
            if error.code.endswith('STORE_INVALID'):
                raise
            return False

    def _busy(self, ledger, target, operation, scope, now):
        gpo = target['scope_target']['gpo_id']
        for j in ledger['jobs']:
            if 'closure' in j:
                continue
            if j['target']['scope_target']['gpo_id'] != gpo:
                continue
            if j['state'] in {'authorized', 'requires_review'} or self._state(j, scope, now) in {'queued', 'leased'}:
                return True
            if operation == STAGE and j['operation'] == STAGE and j['state'] == 'completed' and j['result']['outcome'] == 'staged':
                undone = any(r['operation'] == ROLLBACK and r['state'] == 'completed' and
                    r['result']['outcome'] == 'rolled_back' and r['target']['stage_receipt']['stage_job_id'] == j['id']
                    for r in ledger['jobs'])
                if not undone:
                    return True
        return False

    def _review(self, db, value, actor):
        names = {'expected_revision', 'job_id', 'operation', 'candidate_id',
                 'staging_preview_sha256', 'stage_job_id', 'acknowledge'}
        keys(value, names, names)
        require(guid(actor) and guid(value['job_id']) and guid(value['candidate_id']) and
                type(value['operation']) is str and value['operation'] in ACK and
                value['acknowledge'] == ACK[value['operation']] and is_hash(value['staging_preview_sha256']),
                'STAGING_WRITE_APPROVAL_REQUIRED')
        revision = self.ops._revision(db, value['expected_revision']); scope = scope_id(self._binding(db))
        ledger = self._read(db); now = int(self.clock()); last = ledger['last_poll']
        require(last and last['scope'] == scope and 0 <= now - last['at'] < 90, 'STAGING_WRITE_WORKER_NOT_READY')
        if value['operation'] == STAGE:
            require(value['stage_job_id'] == '', 'STAGING_WRITE_APPROVAL_REQUIRED')
            target = self._stage_target(db, value['candidate_id'], last['release_id'])
        else:
            require(guid(value['stage_job_id']), 'STAGING_ROLLBACK_RECEIPT_REQUIRED')
            target = self._rollback_target(db, ledger, value['candidate_id'], value['stage_job_id'], last['release_id'])
        require(self._in_pilot(target), 'STAGING_WRITE_PILOT_SCOPE_CHANGED')
        require(value['staging_preview_sha256'] == target['preview_record']['PreviewSha256'], 'STAGING_WRITE_PREVIEW_CHANGED')
        review = {'revision': revision, 'job_id': value['job_id'], 'operation': value['operation'],
                  'actor': actor, 'scope_sha256': scope, 'target': target,
                  'intent_sha256': intent_id(scope, value['job_id'], value['operation'], target),
                  'acknowledge': value['acknowledge'], 'read_only': False, 'can_apply_gpo': False}
        review['review_hash'] = digest(review)
        return review

    def review(self, value, actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self._review(db, value, actor)

    def create(self, value, actor):
        names = {'expected_revision', 'job_id', 'operation', 'candidate_id',
                 'staging_preview_sha256', 'stage_job_id', 'acknowledge', 'review_hash'}
        keys(value, names, names); require(guid(actor) and guid(value['job_id']))
        creation = digest({'request': value, 'actor': actor})
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); scope = scope_id(self._binding(db)); ledger = self._read(db)
            old = next((j for j in ledger['jobs'] if j['id'] == value['job_id']), None)
            if old:
                require(self._in_pilot(old['target']), 'STAGING_WRITE_PILOT_SCOPE_CHANGED')
                require(old['creation_sha256'] == creation and old['scope'] == scope, 'STAGING_WRITE_ID_CONFLICT')
                return {'job_id': old['id'], 'recorded': True, 'state': self._state(old, scope, int(self.clock())), 'can_apply_gpo': False}
            p = self._review(db, {k: value[k] for k in names - {'review_hash'}}, actor)
            require(is_hash(value['review_hash']) and secrets.compare_digest(value['review_hash'], p['review_hash']),
                    'STAGING_WRITE_REVIEW_CHANGED')
            require(len(ledger['jobs']) < LIMIT, 'STAGING_WRITE_LIMIT')
            now = int(self.clock())
            from .rollback_retirements import queue_ledger
            busy_ledger = queue_ledger(self, db, ledger, p['target'], p['operation'], scope)
            require(not self._busy(busy_ledger, p['target'], p['operation'], scope, now), 'STAGING_WRITE_GPO_BUSY')
            deadline = p['target']['preview_record']['Preview']['expires_at'] if p['operation'] == STAGE else now + LIFETIME
            ledger['jobs'].append({'id': p['job_id'], 'operation': p['operation'], 'actor': actor, 'scope': scope,
                'created': now, 'deadline': deadline, 'lease_id': '', 'lease_until': 0, 'state': 'queued',
                'intent_sha256': p['intent_sha256'], 'creation_sha256': creation, 'approval_sha256': p['review_hash'],
                'target': p['target'], 'authorized_at': 0, 'authorized_until': 0,
                'authorization_id': '', 'claim_sha256': '', 'result': None})
            self.ops._save(db, SECTION, ledger)
            self.ops._audit(db, 'staging_write_queued:' + p['operation'] + ':' + p['job_id'] + ':actor:' + actor, p['revision'])
            return {'job_id': p['job_id'], 'recorded': True, 'state': 'queued', 'can_apply_gpo': False}

    def poll(self, raw):
        return self._poll(raw, allow_lease=True)

    def probe(self, raw):
        return self._poll(raw, allow_lease=False)

    def _poll(self, raw, *, allow_lease):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); binding = self._binding(db); scope = scope_id(binding)
            request, identity, until, body = self._proof(raw, binding, 'POLL')
            require(set(body) == {'capability', 'release_id'} and body['capability'] == CAPABILITY and guid(body['release_id']))
            ledger = self._read(db); now = int(self.clock())
            ledger['polls'] = [p for p in ledger['polls'] if now < p['until']]
            require(len(ledger['polls']) < 128 and all(p['id'] != identity for p in ledger['polls']), 'STAGING_WRITE_POLL_REPLAY')
            ledger['polls'].append({'id': identity, 'until': until})
            job = None
            if allow_lease:
                ledger['last_poll'] = {'scope': scope, 'at': now, 'release_id': body['release_id']}
                # Offer only once. Lost offer/lease never causes automatic re-leasing.
                job = next((j for j in ledger['jobs'] if j['state'] == 'queued' and
                    self._state(j, scope, now) == 'queued' and j['target']['writer_release_id'] == body['release_id'] and
                    self._current(db, ledger, j)), None)
                if job:
                    job.update(state='leased', lease_id=secrets.token_hex(32), lease_until=min(now + 90, job['deadline']))
            self.ops._save(db, SECTION, ledger)
            return {'format': 1, 'request_id': request, 'scope_sha256': scope,
                    'job_id': job['id'] if job else '', 'operation': job['operation'] if job else '',
                    'lease_id': job['lease_id'] if job else '', 'intent_sha256': job['intent_sha256'] if job else '',
                    'expires_at': job['lease_until'] if job else 0, 'target': copy.deepcopy(job['target']) if job else None,
                    'write_authorized': False, 'can_apply_gpo': False}

    def claim(self, raw):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); binding = self._binding(db); scope = scope_id(binding)
            request, proof_hash, _, body = self._proof(raw, binding, 'CLAIM')
            keys(body, {'job_id', 'lease_id', 'intent_sha256', 'target_sha256', 'release_id'},
                       {'job_id', 'lease_id', 'intent_sha256', 'target_sha256', 'release_id'})
            ledger = self._read(db); now = int(self.clock())
            j = next((j for j in ledger['jobs'] if j['id'] == body['job_id']), None)
            require(j and j['scope'] == scope and self._state(j, scope, now) == 'leased', 'STAGING_WRITE_NOT_CLAIMABLE')
            require(body['lease_id'] == j['lease_id'] and body['intent_sha256'] == j['intent_sha256'] and
                    body['target_sha256'] == digest(j['target']) and body['release_id'] == j['target']['writer_release_id'] and
                    self._current(db, ledger, j), 'STAGING_WRITE_CLAIM_CHANGED')
            end = min(now + CLAIM_LIFETIME, j['lease_until'])
            require(now < end, 'STAGING_WRITE_NOT_CLAIMABLE')
            j.update(state='authorized', authorized_at=now, authorized_until=end,
                     authorization_id=secrets.token_hex(32), claim_sha256=proof_hash)
            self.ops._save(db, SECTION, ledger)
            self.ops._audit(db, 'staging_write_authorized:' + j['id'],
                            db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0])
            return {'format': 1, 'request_id': request, 'job_id': j['id'], 'operation': j['operation'],
                    'intent_sha256': j['intent_sha256'], 'target_sha256': digest(j['target']),
                    'authorization_id': j['authorization_id'], 'expires_at': end,
                    'write_authorized': True, 'can_apply_gpo': False}

    def complete(self, raw):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); binding = self._binding(db); scope = scope_id(binding)
            request, _, _, body = self._proof(raw, binding, 'RESULT'); ledger = self._read(db); now = int(self.clock())
            j = next((j for j in ledger['jobs'] if j['id'] == body.get('job_id')), None)
            require(j and j['scope'] == scope and self._result_valid(body, j))
            if j['state'] in {'completed', 'requires_review'}:
                require(j['result'] == body, 'STAGING_WRITE_RESULT_CONFLICT')
            else:
                require((j['state'] == 'authorized' or self._state(j, scope, now) == 'leased') and
                        0 <= now - body['checked_at'] <= RESULT_GRACE, 'STAGING_WRITE_RESULT_EXPIRED')
                # Do not discard outcome evidence merely because the plan changed
                # after authorization. Never use this result to authorize a new job.
                j.update(state='requires_review' if body['outcome'] == 'requires_review' else 'completed', result=body)
                self.ops._save(db, SECTION, ledger)
                self.ops._audit(db, 'staging_write_result:' + j['id'] + ':' + body['outcome'],
                                db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0])
            return {'format': 1, 'request_id': request, 'job_id': j['id'],
                    'result_recorded': True, 'can_apply_gpo': False}

    def status(self):
        with self.store.connect() as db:
            db.execute('BEGIN'); ledger = self._read(db); now = int(self.clock())
            try:
                scope = scope_id(self._binding(db))
            except (JobError, RegistryError) as error:
                if error.code.endswith('STORE_INVALID'):
                    raise
                scope = None
            return {'revision': db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0],
                    'source_only': True, 'execution_adapter_available': False, 'can_apply_gpo': False,
                    'jobs': [{'id': j['id'], 'operation': j['operation'], 'state': self._state(j, scope, now),
                              'authorization_issued': bool(j['authorization_id']),
                              'peer_reported_outcome': j['result']['outcome'] if j['result'] else None,
                              'peer_reported_reason': j['result']['reason'] if j['result'] else None,
                              'peer_reported_filesystem_effects': j['result']['filesystem_effects'] if j['result'] else None,
                              'peer_reported_checked_at': j['result']['checked_at'] if j['result'] else None,
                              'customer_filesystem_attested': False} for j in reversed(ledger['jobs'])]}

    def reconcile_readonly(self, evidence):
        """Compare a trusted local Windows review projection with saved ledger data."""
        self._validate_reconciliation_evidence(evidence)
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self._compare_reconciliation(db, evidence)[0]

    @staticmethod
    def _validate_reconciliation_evidence(evidence):
        fields = {'job_id', 'scope_sha256', 'intent_sha256', 'result_body_sha256', 'accepted_ack'}
        keys(evidence, fields, fields)
        local_hash = evidence['result_body_sha256']
        accepted_ack = evidence['accepted_ack']
        require(guid(evidence['job_id']) and is_hash(evidence['scope_sha256']) and
                is_hash(evidence['intent_sha256']) and (local_hash == '' or is_hash(local_hash)) and
                type(accepted_ack) is bool and (not accepted_ack or local_hash != ''),
                'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')

    def _compare_reconciliation(self, db, evidence):
        job = next((j for j in self._read(db)['jobs'] if j['id'] == evidence['job_id']), None)
        if job is None:
            return {'comparison': 'server_job_missing'}, job
        if job['scope'] != evidence['scope_sha256'] or job['intent_sha256'] != evidence['intent_sha256']:
            return {'comparison': 'job_identity_conflict'}, job
        local_hash = evidence['result_body_sha256']
        result = job['result']
        if result is None:
            comparison = 'server_result_missing' if local_hash else 'result_pending_on_both_sides'
        elif not local_hash:
            comparison = 'local_result_missing'
        elif digest(result) != local_hash:
            comparison = 'result_conflict'
        else:
            comparison = 'result_matches' if evidence['accepted_ack'] else 'result_matches_ack_missing'
        return ({'comparison': comparison, 'stored_state': job['state'],
                 'server_outcome': result['outcome'] if result else None}, job)

    def _validate_reconciliation_decision(self, value, actor, *, confirm=False):
        required = {'expected_revision', 'evidence', 'decision'}
        if confirm:
            required.update({'review_hash', 'acknowledge'})
        keys(value, required | {'reconciliation_receipt', 'stage_lock_evidence', 'consumed_stage_proof'}, required)
        self._validate_reconciliation_evidence(value['evidence'])
        decision = value['decision']
        require(guid(actor) and type(decision) is str and
                decision in {'keep_under_review', 'acknowledge_saved_result', *RELEASE_ACK},
                'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')
        acknowledgement = RELEASE_ACK.get(decision, 'record_reconciliation_decision')
        require((decision in RELEASE_ACK) == ('reconciliation_receipt' in value) and
                (decision == RELEASE_APPROVAL) == ('stage_lock_evidence' in value) and
                (decision == CONSUMED_RELEASE_APPROVAL) == ('consumed_stage_proof' in value) and
                (not confirm or (is_hash(value['review_hash']) and
                                 value['acknowledge'] == acknowledgement)),
                'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')
        if decision in RELEASE_ACK:
            receipt = value['reconciliation_receipt']
            fields = {'revision', 'review_hash'}
            keys(receipt, fields, fields)
            require(type(receipt['revision']) is int and 1 <= receipt['revision'] < 2**53 and
                    is_hash(receipt['review_hash']), 'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')
        if decision == RELEASE_APPROVAL:
            lock = value['stage_lock_evidence']
            hashes = {'scope_sha256', 'intent_sha256', 'result_body_sha256', 'accepted_ack_sha256',
                      'completion_sha256', 'lock_sha256'}
            fields = hashes | {'format', 'slot', 'gpo_id', 'job_id'}
            keys(lock, fields, fields)
            slot = lock['slot']
            require(lock['format'] == 'AuthWireRefusedStageLockEvidenceV1' and
                    type(slot) is str and len(slot) == 6 and slot.isascii() and slot.isdecimal() and slot != '000000' and
                    guid(lock['gpo_id']) and guid(lock['job_id']) and all(is_hash(lock[field]) for field in hashes),
                    'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')
        if decision == CONSUMED_RELEASE_APPROVAL:
            proof = value['consumed_stage_proof']
            keys(proof, {'Body', 'Signature'}, {'Body', 'Signature'})
            body, signature = proof['Body'], proof['Signature']
            empty = type(body) is dict and body.get('format') == EMPTY_RECOVERY_FORMAT
            intent = type(body) is dict and body.get('format') in {INTENT_RECOVERY_FORMAT, EMPTY_RECOVERY_FORMAT}
            fields = RECOVERY_HASH_FIELDS | RECOVERY_TIMES | {'format', 'job_id', 'gpo_id'}
            hashes_ = set(RECOVERY_HASH_FIELDS)
            if intent:
                fields |= INTENT_RECOVERY_HASHES | (EMPTY_RECOVERY_ASSERTIONS if empty else INTENT_RECOVERY_ASSERTIONS) | {'filesystem_operation_id'}
                if empty:
                    fields |= EMPTY_RECOVERY_HASHES
                    hashes_ |= EMPTY_RECOVERY_HASHES
                hashes_ |= INTENT_RECOVERY_HASHES
            keys(body, fields, fields)
            require(body['format'] in {'AuthWireConsumedStageRecoveryEvidenceV1', INTENT_RECOVERY_FORMAT, EMPTY_RECOVERY_FORMAT} and
                    guid(body['gpo_id']) and guid(body['job_id']) and
                    all(is_hash(body[field]) for field in hashes_) and
                    all(type(body[field]) is int and 0 < body[field] < 2**40 for field in RECOVERY_TIMES) and
                    type(signature) is str and 1 <= len(signature) <= 684 and signature.isascii(),
                    'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')
            if intent:
                require(guid(body['filesystem_operation_id']) and body['filesystem_operation_id'] != body['job_id'] and
                        all(body[field] is True for field in (EMPTY_RECOVERY_ASSERTIONS if empty else INTENT_RECOVERY_ASSERTIONS)),
                        'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')

    @staticmethod
    def _reconciliation_event(value, actor):
        job_id = value['evidence']['job_id']
        decision = value['decision']
        request_hash = digest({'actor': actor, 'request': value})
        return f'staging_write_reconciliation:{job_id}:{decision}:actor:{actor}:request:{request_hash}'

    def _require_refused_stage_release(self, db, value, actor, comparison, job):
        require(comparison['comparison'] == 'result_matches' and
                comparison.get('stored_state') == 'completed' and
                comparison.get('server_outcome') == 'refused_before_authorization' and
                job['operation'] == STAGE and not job['authorization_id'] and
                job['scope'] == scope_id(self._binding(db)), 'STAGING_WRITE_RELEASE_EVIDENCE_CONFLICT')
        lock = value['stage_lock_evidence']
        evidence = value['evidence']
        expected_lock = {'format': 'AuthWireWriteGpoLockV1', 'job_id': job['id'], 'intent_sha256': job['intent_sha256']}
        require(lock['gpo_id'] == job['target']['scope_target']['gpo_id'] and
                all(lock[field] == evidence[field] for field in
                    ('job_id', 'scope_sha256', 'intent_sha256', 'result_body_sha256')) and
                lock['lock_sha256'] == digest(expected_lock), 'STAGING_WRITE_RELEASE_EVIDENCE_CONFLICT')
        self._require_release_receipt(db, value, actor, 'acknowledge_saved_result')

    def _require_release_receipt(self, db, value, actor, decision):
        receipt = value['reconciliation_receipt']
        prior = {'expected_revision': receipt['revision'] - 1, 'evidence': value['evidence'],
                 'decision': decision, 'review_hash': receipt['review_hash'],
                 'acknowledge': 'record_reconciliation_decision'}
        require(db.execute('SELECT 1 FROM audit WHERE revision=? AND event=?',
            (receipt['revision'], self._reconciliation_event(prior, actor))).fetchone(),
            'STAGING_WRITE_RELEASE_RECONCILIATION_REQUIRED')

    def _require_consumed_stage_release(self, db, value, actor, comparison, job):
        require(self.pilot_gpo_id is not None, 'STAGING_WRITE_RECOVERY_PILOT_REQUIRED')
        binding = self._binding(db)
        conflict = 'STAGING_WRITE_RECOVERY_EVIDENCE_CONFLICT'
        require(comparison['comparison'] == 'result_matches' and
                comparison.get('stored_state') == 'requires_review' and
                comparison.get('server_outcome') == 'requires_review' and
                job['operation'] == STAGE and job['authorization_id'] and
                job['scope'] == scope_id(binding) and self._in_pilot(job['target']), conflict)
        result = job['result']
        require(result['reason'] == 'OUTCOME_UNKNOWN' and
                result['journal_sha256'] == result['tree_sha256'] == '', conflict)
        proof = value['consumed_stage_proof']
        body = proof['Body']
        approved = job['target']['preview_record']
        observed = body['observed_at']
        observed_preview = approved['Preview'] | {'checked_at': observed, 'expires_at': observed + 90}
        expected_lock = {'format': 'AuthWireWriteGpoLockV1', 'job_id': job['id'],
                         'intent_sha256': job['intent_sha256']}
        require(all(body[field] == value['evidence'][field] for field in
                    ('job_id', 'scope_sha256', 'intent_sha256', 'result_body_sha256')) and
                body['gpo_id'] == self.pilot_gpo_id and body['lock_sha256'] == digest(expected_lock) and
                body['grant_expires_at'] == job['authorized_until'] and
                observed >= max(job['authorized_until'], result['checked_at']) and
                body['expires_at'] == observed + 60 and
                body['approved_preview_sha256'] == approved['PreviewSha256'] and
                body['observed_preview_sha256'] == preview_hash(observed_preview) and
                body['baseline_inventory_sha256'] == approved['Preview']['baseline_inventory_sha256'], conflict)
        self._require_release_receipt(db, value, actor, 'keep_under_review')
        try:
            signature = base64.b64decode(proof['Signature'], validate=True)
            public = serialization.load_pem_public_key(binding.public_key_pem)
            require(isinstance(public, rsa.RSAPublicKey) and len(signature) == public.key_size // 8 and
                    base64.b64encode(signature).decode('ascii') == proof['Signature'], conflict)
            purpose = (EMPTY_RECOVERY_FRAME if body['format'] == EMPTY_RECOVERY_FORMAT else
                       INTENT_RECOVERY_FRAME if body['format'] == INTENT_RECOVERY_FORMAT else RECOVERY_FRAME)
            frame = f"{purpose}\n{digest(body)}\n".encode('ascii')
            public.verify(signature, frame, padding.PKCS1v15(), hashes.SHA256())
        except (InvalidSignature, ValueError, TypeError):
            raise JobError(conflict) from None
        require(observed <= int(self.clock()) < body['expires_at'], 'STAGING_WRITE_RECOVERY_EVIDENCE_EXPIRED')

    def _reconciliation_decision_review(self, db, value, actor):
        revision = self.ops._revision(db, value['expected_revision'])
        evidence = value['evidence']
        comparison, job = self._compare_reconciliation(db, evidence)
        if value['decision'] == 'acknowledge_saved_result':
            # This acknowledges the exact already accepted uncertain RESULT;
            # it never completes/reopens the job, renews a grant or unlocks GPO.
            # Refusal-only and consumed-stage release gates stay unchanged.
            result = job['result'] if job else None
            uncertain_rollback = bool(job and result and job['operation'] == ROLLBACK and
                job['state'] == 'requires_review' and job['authorization_id'] and
                result['authorization_id'] == job['authorization_id'] and
                result['outcome'] == 'requires_review' and result['reason'] == 'OUTCOME_UNKNOWN' and
                result['filesystem_effects'] == 'unconfirmed' and
                result['journal_sha256'] == result['tree_sha256'] == '' and
                int(self.clock()) >= job['authorized_until'] and evidence['accepted_ack'])
            require(comparison['comparison'] in {'result_matches', 'result_matches_ack_missing'} and
                    (comparison.get('stored_state') == 'completed' or uncertain_rollback),
                    'STAGING_WRITE_RECONCILIATION_CONFLICT')
        review = {'revision': revision, 'actor': actor, 'job_id': evidence['job_id'],
                  'decision': value['decision'], **comparison}
        if value['decision'] == RELEASE_APPROVAL:
            self._require_refused_stage_release(db, value, actor, comparison, job)
            review.update(gpo_id=job['target']['scope_target']['gpo_id'],
                          stage_lock_evidence_sha256=digest(value['stage_lock_evidence']),
                          reconciliation_receipt=value['reconciliation_receipt'])
        if value['decision'] == CONSUMED_RELEASE_APPROVAL:
            self._require_consumed_stage_release(db, value, actor, comparison, job)
            proof = value['consumed_stage_proof']
            review.update(gpo_id=proof['Body']['gpo_id'], consumed_stage_proof_sha256=digest(proof),
                          evidence_expires_at=proof['Body']['expires_at'],
                          reconciliation_receipt=value['reconciliation_receipt'])
        review['review_hash'] = digest({'domain': 'AuthWireStagingWriteReconciliationV1',
            'review': review, 'evidence': evidence, 'stored_job_sha256': digest(job)})
        return review

    def review_reconciliation(self, value, actor):
        from . import stage_lock_handovers
        if type(value) is dict and value.get('decision') == stage_lock_handovers.DECISION:
            return stage_lock_handovers.review(self, value, actor)
        if type(value) is dict and value.get('decision') == 'accept_consumed_rollback_retirement':
            from .rollback_retirements import review
            return review(self, value, actor)
        self._validate_reconciliation_decision(value, actor)
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self._reconciliation_decision_review(db, value, actor)

    def record_reconciliation(self, value, actor):
        from . import stage_lock_handovers
        if type(value) is dict and value.get('decision') == stage_lock_handovers.DECISION:
            return stage_lock_handovers.record(self, value, actor)
        if type(value) is dict and value.get('decision') == 'accept_consumed_rollback_retirement':
            from .rollback_retirements import record
            return record(self, value, actor)
        self._validate_reconciliation_decision(value, actor, confirm=True)
        job_id = value['evidence']['job_id']
        decision = value['decision']
        event = self._reconciliation_event(value, actor)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            saved = db.execute('SELECT revision FROM audit WHERE event=? LIMIT 1', (event,)).fetchone()
            if saved is None:
                input_value = {k: v for k, v in value.items() if k not in {'review_hash', 'acknowledge'}}
                review = self._reconciliation_decision_review(db, input_value, actor)
                require(secrets.compare_digest(value['review_hash'], review['review_hash']),
                        'STAGING_WRITE_RECONCILIATION_REVIEW_CHANGED')
                self.ops._audit(db, event, review['revision'])
                revision = review['revision'] + 1
            else:
                revision = saved[0]
        result = {'job_id': job_id, 'decision': decision, 'decision_recorded': True, 'revision': revision}
        if decision == RELEASE_APPROVAL:
            result['stage_lock_evidence_sha256'] = digest(value['stage_lock_evidence'])
        if decision == CONSUMED_RELEASE_APPROVAL:
            result['consumed_stage_proof_sha256'] = digest(value['consumed_stage_proof'])
        return result

    @staticmethod
    def _closure_event(record):
        return ('staging_write_consumed_closed:' + record['request']['closure']['Body']['job_id'] +
                ':actor:' + record['actor'] + ':request:' + digest(record['request']))

    def _validate_closure_proof(self, db, request, job):
        keys(request, {'approval', 'approval_revision', 'closure'},
             {'approval', 'approval_revision', 'closure'})
        approval, proof = request['approval'], request['closure']
        self._validate_reconciliation_decision(approval, job['closure']['actor']
                                              if 'closure' in job else job['actor'], confirm=True)
        # The independently audited approval actor is checked by the caller.
        require(approval['decision'] == CONSUMED_RELEASE_APPROVAL and
                type(request['approval_revision']) is int and
                request['approval_revision'] == approval['expected_revision'] + 1,
                'STAGING_WRITE_CLOSURE_REJECTED')
        keys(proof, {'Body', 'Signature'}, {'Body', 'Signature'})
        body = proof['Body']; original = approval['consumed_stage_proof']['Body']
        hashes_ = {'scope_sha256', 'intent_sha256', 'result_body_sha256', 'completion_sha256',
                   'lock_sha256', 'consumed_stage_proof_sha256', 'approval_request_sha256'}
        fields = hashes_ | {'format', 'job_id', 'gpo_id', 'approval_revision', 'closed_at',
                            'evidence_expires_at', 'lock_released'}
        empty = original['format'] == EMPTY_RECOVERY_FORMAT
        intent = original['format'] in {INTENT_RECOVERY_FORMAT, EMPTY_RECOVERY_FORMAT}
        if intent:
            fields |= {'filesystem_intent_sha256', 'filesystem_operation_id'}
        if empty:
            fields |= EMPTY_RECOVERY_HASHES
        keys(body, fields, fields)
        require(body['format'] == (EMPTY_CLOSURE_FORMAT if empty else INTENT_CLOSURE_FORMAT if intent else 'AuthWireConsumedStageClosureV1') and
                body['job_id'] == job['id'] and body['gpo_id'] == job['target']['scope_target']['gpo_id'] and
                all(is_hash(body[k]) for k in hashes_) and
                all(body[k] == original[k] for k in
                    ('scope_sha256', 'intent_sha256', 'result_body_sha256', 'completion_sha256', 'lock_sha256')) and
                body['scope_sha256'] == job['scope'] and body['intent_sha256'] == job['intent_sha256'] and
                body['result_body_sha256'] == digest(job['result']) and
                body['consumed_stage_proof_sha256'] == digest(approval['consumed_stage_proof']) and
                body['approval_request_sha256'] == digest(approval) and
                type(body['approval_revision']) is int and body['approval_revision'] == request['approval_revision'] and
                type(body['closed_at']) is int and
                type(body['evidence_expires_at']) is int and
                body['evidence_expires_at'] == original['expires_at'] and
                original['observed_at'] <= body['closed_at'] < original['expires_at'] and
                body['lock_released'] is True,
                'STAGING_WRITE_CLOSURE_REJECTED')
        if intent:
            require(body['filesystem_intent_sha256'] == original['filesystem_intent_sha256'] and
                    body['filesystem_operation_id'] == original['filesystem_operation_id'],
                    'STAGING_WRITE_CLOSURE_REJECTED')
        if empty:
            require(all(is_hash(body[k]) and body[k] == original[k] for k in EMPTY_RECOVERY_HASHES),
                    'STAGING_WRITE_CLOSURE_REJECTED')
        try:
            signature = base64.b64decode(proof['Signature'], validate=True)
            public = serialization.load_pem_public_key(self._binding(db).public_key_pem)
            require(isinstance(public, rsa.RSAPublicKey) and len(signature) == public.key_size // 8 and
                    base64.b64encode(signature).decode('ascii') == proof['Signature'],
                    'STAGING_WRITE_CLOSURE_REJECTED')
            purpose = EMPTY_CLOSURE_FRAME if empty else INTENT_CLOSURE_FRAME if intent else CLOSURE_FRAME
            public.verify(signature, f"{purpose}\n{digest(body)}\n".encode('ascii'),
                          padding.PKCS1v15(), hashes.SHA256())
        except (InvalidSignature, ValueError, TypeError):
            raise JobError('STAGING_WRITE_CLOSURE_REJECTED') from None
        return body

    def _validate_saved_closure(self, db, job):
        record = job['closure']
        keys(record, {'request', 'actor', 'revision'}, {'request', 'actor', 'revision'})
        require(guid(record['actor']) and type(record['revision']) is int and record['revision'] > 0 and
                job['state'] == 'requires_review' and job['operation'] == STAGE and job['authorization_id'] and
                job['result']['reason'] == 'OUTCOME_UNKNOWN' and
                job['result']['journal_sha256'] == job['result']['tree_sha256'] == '',
                'STAGING_WRITE_CLOSURE_STORE_INVALID')
        self._validate_closure_proof(db, record['request'], job)
        request = record['request']
        require(db.execute('SELECT 1 FROM audit WHERE revision=? AND event=?',
                (request['approval_revision'],
                 self._reconciliation_event(request['approval'], record['actor']))).fetchone() and
                db.execute('SELECT 1 FROM audit WHERE revision=? AND event=?',
                           (record['revision'], self._closure_event(record))).fetchone(),
                'STAGING_WRITE_CLOSURE_STORE_INVALID')

    def close_consumed_stage(self, value, actor):
        """Retain the uncertain result; retire only the explicitly approved blocker."""
        keys(value, {'approval', 'approval_revision', 'closure'},
             {'approval', 'approval_revision', 'closure'})
        require(guid(actor), 'STAGING_WRITE_CLOSURE_REJECTED')
        self._validate_reconciliation_decision(value['approval'], actor, confirm=True)
        require(value['approval']['decision'] == CONSUMED_RELEASE_APPROVAL and
                type(value['approval_revision']) is int and
                value['approval_revision'] == value['approval']['expected_revision'] + 1,
                'STAGING_WRITE_CLOSURE_REJECTED')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            ledger = self._read(db)
            job = next((j for j in ledger['jobs'] if j['id'] == value['approval']['evidence']['job_id']), None)
            require(job is not None, 'STAGING_WRITE_CLOSURE_REJECTED')
            if 'closure' in job:
                record = job['closure']
                require(record['actor'] == actor and record['request'] == value,
                        'STAGING_WRITE_CLOSURE_CONFLICT')
            else:
                revision = self.ops._revision(db, value['approval_revision'])
                require(db.execute('SELECT 1 FROM audit WHERE revision=? AND event=?',
                        (revision, self._reconciliation_event(value['approval'], actor))).fetchone(),
                        'STAGING_WRITE_RELEASE_APPROVAL_CONFLICT')
                comparison, _ = self._compare_reconciliation(db, value['approval']['evidence'])
                self._require_consumed_stage_release(db, value['approval'], actor, comparison, job)
                body = self._validate_closure_proof(db, value, job)
                require(body['closed_at'] <= int(self.clock()) < body['evidence_expires_at'],
                        'STAGING_WRITE_RECOVERY_EVIDENCE_EXPIRED')
                record = {'request': copy.deepcopy(value), 'actor': actor, 'revision': revision + 1}
                job['closure'] = record
                self.ops._save(db, SECTION, ledger)
                self.ops._audit(db, self._closure_event(record), revision)
            return {'job_id': job['id'], 'gpo_id': job['target']['scope_target']['gpo_id'],
                    'closed': True, 'closure_revision': record['revision'],
                    'closure_sha256': digest(value['closure']), 'can_apply_gpo': False}

    def verify_stage_lock_release_approval(self, value, actor):
        """Recheck an exact recorded approval and current scope in one read snapshot."""
        keys(value, {'approval', 'approval_revision'}, {'approval', 'approval_revision'})
        approval = value['approval']
        self._validate_reconciliation_decision(approval, actor, confirm=True)
        revision = value['approval_revision']
        decision = approval['decision']
        require(decision in RELEASE_ACK and type(revision) is int and
                1 <= revision < 2**53 and type(approval['expected_revision']) is int and
                revision == approval['expected_revision'] + 1, 'STAGING_WRITE_RECONCILIATION_INPUT_INVALID')
        with self.store.connect() as db:
            db.execute('BEGIN')
            require(db.execute('SELECT 1 FROM audit WHERE revision=? AND event=?',
                (revision, self._reconciliation_event(approval, actor))).fetchone(),
                'STAGING_WRITE_RELEASE_APPROVAL_CONFLICT')
            comparison, job = self._compare_reconciliation(db, approval['evidence'])
            if decision == CONSUMED_RELEASE_APPROVAL:
                self._require_consumed_stage_release(db, approval, actor, comparison, job)
                proof = approval['consumed_stage_proof']
                return {'job_id': job['id'], 'gpo_id': proof['Body']['gpo_id'],
                        'decision': decision, 'approval_revision': revision, 'approval_verified': True,
                        'approval_request_sha256': digest(approval),
                        'consumed_stage_proof_sha256': digest(proof),
                        'evidence_expires_at': proof['Body']['expires_at']}
            self._require_refused_stage_release(db, approval, actor, comparison, job)
            require(not self._busy(self._read(db), job['target'], STAGE, job['scope'], int(self.clock())),
                    'STAGING_WRITE_GPO_BUSY')
        return {'job_id': job['id'], 'gpo_id': job['target']['scope_target']['gpo_id'],
                'decision': RELEASE_APPROVAL, 'approval_revision': revision, 'approval_verified': True,
                'stage_lock_evidence_sha256': digest(approval['stage_lock_evidence'])}

