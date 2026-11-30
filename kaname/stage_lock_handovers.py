"""Accept signed historical GPO lock handovers without changing old write jobs."""
import base64
import binascii
import hashlib
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .connector_jobs import JobError, guid, require, scope_id
from .connector_registry import digest
from .models import keys, strict_json
from .rollback_retirements import integer, is_hash

SECTION = 'windows_rolled_back_stage_handovers_v1'
DECISION = 'accept_rolled_back_stage_lock_handover'
ACK = 'record_historical_lock_preserve_original_jobs'
DOMAIN = 'AUTHWIRE-ROLLED-BACK-STAGE-LOCK-RELEASE-V1'
REJECTED = 'STAGING_WRITE_HANDOVER_REJECTED'
CONFLICT = 'STAGING_WRITE_HANDOVER_CONFLICT'
STORE_INVALID = 'STAGING_WRITE_HANDOVER_STORE_INVALID'


def exact(value, names):
    allowed = set(names.split())
    keys(value, allowed, allowed)


def request(value, actor, confirm=False):
    exact(value, 'expected_revision decision handover review_hash acknowledge' if confirm else
          'expected_revision decision handover')
    require(guid(actor) and integer(value['expected_revision']) and value['decision'] == DECISION, REJECTED)
    if confirm:
        require(is_hash(value['review_hash']) and value['acknowledge'] == ACK, REJECTED)


def decode(value, maximum):
    require(type(value) is str and 0 < len(value) <= ((maximum + 2) // 3) * 4, REJECTED)
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise JobError(REJECTED) from None
    require(0 < len(raw) <= maximum and base64.b64encode(raw).decode('ascii') == value, REJECTED)
    return raw


def verify(jobs, db, ledger, handover):
    from .staging_write_jobs import ROLLBACK, STAGE

    exact(handover, 'release historical_lock rollback_accepted')
    release = handover['release']
    exact(release, 'Body Signature')
    body = release['Body']
    exact(body, 'format binding_scope gpo_id stage_job_id rollback_job_id stage_intent_sha256 '
          'stage_result_sha256 rollback_result_sha256 rollback_ack_sha256 lock_bytes_sha256 baseline_sha256 sealed_at')
    require(body['format'] == 'AuthWireRolledBackStageLockReleaseV1' and
            all(guid(body[name]) for name in ('gpo_id', 'stage_job_id', 'rollback_job_id')) and
            all(is_hash(body[name]) for name in ('binding_scope', 'stage_intent_sha256', 'stage_result_sha256',
                'rollback_result_sha256', 'rollback_ack_sha256', 'lock_bytes_sha256', 'baseline_sha256')) and
            integer(body['sealed_at']) and body['sealed_at'] <= int(jobs.clock()), REJECTED)
    binding = jobs._binding(db)
    require(body['binding_scope'] == scope_id(binding) and
            getattr(jobs, 'pilot_gpo_id', None) in (None, body['gpo_id']), REJECTED)
    public = serialization.load_pem_public_key(binding.public_key_pem)
    signature = decode(release['Signature'], 512)
    require(isinstance(public, rsa.RSAPublicKey) and len(signature) == public.key_size // 8, REJECTED)
    try:
        public.verify(signature, (DOMAIN + '\n' + digest(body) + '\n').encode('ascii'),
                      padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise JobError('STAGING_WRITE_HANDOVER_SIGNATURE_REJECTED') from None

    by_id = {job['id']: job for job in ledger['jobs']}
    stage = by_id.get(body['stage_job_id'])
    rollback = by_id.get(body['rollback_job_id'])
    require(stage is not None and rollback is not None, REJECTED)
    for job, operation, outcome, result_hash in (
            (stage, STAGE, 'staged', body['stage_result_sha256']),
            (rollback, ROLLBACK, 'rolled_back', body['rollback_result_sha256'])):
        require(job['operation'] == operation and job['state'] == 'completed' and 'closure' not in job and
                job['scope'] == body['binding_scope'] and job['target']['scope_target']['gpo_id'] == body['gpo_id'] and
                job['result']['outcome'] == outcome and digest(job['result']) == result_hash and
                job['result']['checked_at'] <= body['sealed_at'], REJECTED)
        require(db.execute('SELECT 1 FROM audit WHERE event=? LIMIT 1',
                           (f"staging_write_result:{job['id']}:{outcome}",)).fetchone(), REJECTED)

    receipt = {'stage_job_id': stage['id'], 'complete_journal_sha256': stage['result']['journal_sha256'],
               'staged_tree_sha256': stage['result']['tree_sha256']}
    require(rollback['target'] == (stage['target'] | {'stage_receipt': receipt,
                'writer_release_id': rollback['target']['writer_release_id']}) and
            stage['intent_sha256'] == body['stage_intent_sha256'] and
            stage['target']['preview_record']['Preview']['baseline_inventory_sha256'] == body['baseline_sha256'], REJECTED)

    lock = decode(handover['historical_lock'], 1024)
    require(hashlib.sha256(lock).hexdigest() == body['lock_bytes_sha256'] and strict_json(lock) == {
        'format': 'AuthWireWriteGpoLockV1', 'job_id': stage['id'], 'intent_sha256': stage['intent_sha256']}, REJECTED)
    accepted = handover['rollback_accepted']
    exact(accepted, 'format job_id body_sha256 request_id ack')
    exact(accepted['ack'], 'format request_id job_id result_recorded can_apply_gpo')
    require(is_hash(accepted['request_id']) and accepted == {
        'format': 'AuthWireRollbackResultAcceptedV1', 'job_id': rollback['id'],
        'body_sha256': body['rollback_result_sha256'], 'request_id': accepted['request_id'],
        'ack': {'format': 1, 'request_id': accepted['request_id'], 'job_id': rollback['id'],
                'result_recorded': True, 'can_apply_gpo': False}} and type(accepted['ack']['format']) is int and
            accepted['ack']['result_recorded'] is True and accepted['ack']['can_apply_gpo'] is False and
            digest(accepted) == body['rollback_ack_sha256'], REJECTED)
    return body


def review_hash(value, actor):
    return digest({'domain': DECISION, 'request': value, 'actor': actor})


def event(actor, body, proof):
    return f"staging_write_lock_handover:{body['stage_job_id']}:actor:{actor}:proof:{digest(proof)}"


def entries(jobs, db, ledger):
    row = db.execute('SELECT payload FROM runtime_settings WHERE name=?', (SECTION,)).fetchone()
    if row is None:
        return [], {}
    try:
        require(type(row[0]) is str and len(row[0]) <= 131072, STORE_INVALID)
        stored = strict_json(row[0])
        exact(stored, 'format records')
        records = stored['records']
        require(type(stored['format']) is int and stored['format'] == 1 and
                type(records) is list and len(records) <= 32, STORE_INVALID)
        verified = {}
        for item in records:
            exact(item, 'actor revision recorded_at request')
            actor, value = item['actor'], item['request']
            request(value, actor)
            body = verify(jobs, db, ledger, value['handover'])
            stage_id = body['stage_job_id']
            require(stage_id not in verified and integer(item['recorded_at']) and
                    body['sealed_at'] <= item['recorded_at'] <= int(jobs.clock()) and
                    type(item['revision']) is int and item['revision'] == value['expected_revision'] + 1 and
                    db.execute('SELECT 1 FROM audit WHERE revision=? AND event=?',
                               (item['revision'], event(actor, body, value))).fetchone(), STORE_INVALID)
            verified[stage_id] = body
        return records, verified
    except (JobError, ValueError, TypeError, KeyError, RecursionError):
        raise JobError(STORE_INVALID) from None


def receipt(body, revision):
    return {name: body[name] for name in ('stage_job_id', 'rollback_job_id', 'gpo_id')} | {
        'decision': DECISION, 'revision': revision, 'original_state_preserved': True,
        'authority_renewed': False, 'can_apply_gpo': False}


def review(jobs, value, actor):
    request(value, actor)
    with jobs.store.connect() as db:
        db.execute('BEGIN')
        jobs.ops._revision(db, value['expected_revision'])
        ledger = jobs._read(db)
        _, verified = entries(jobs, db, ledger)
        body = verify(jobs, db, ledger, value['handover'])
        require(body['stage_job_id'] not in verified, CONFLICT)
        return receipt(body, value['expected_revision']) | {'review_hash': review_hash(value, actor)}


def record(jobs, value, actor):
    request(value, actor, confirm=True)
    reviewed = {k: v for k, v in value.items() if k not in {'review_hash', 'acknowledge'}}
    require(secrets.compare_digest(value['review_hash'], review_hash(reviewed, actor)),
            'STAGING_WRITE_HANDOVER_REVIEW_CHANGED')
    with jobs.store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger = jobs._read(db)
        records, verified = entries(jobs, db, ledger)
        body = verify(jobs, db, ledger, value['handover'])
        if body['stage_job_id'] in verified:
            old = next(item for item in records if item['request']['handover']['release']['Body']['stage_job_id'] == body['stage_job_id'])
            require(old['actor'] == actor and old['request'] == reviewed, CONFLICT)
            revision = old['revision']
        else:
            revision = jobs.ops._revision(db, value['expected_revision']) + 1
            require(len(records) < 32, 'STAGING_WRITE_HANDOVER_LIMIT')
            records.append({'actor': actor, 'request': reviewed, 'revision': revision, 'recorded_at': int(jobs.clock())})
            jobs.ops._save(db, SECTION, {'format': 1, 'records': records})
            jobs.ops._audit(db, event(actor, body, reviewed), revision - 1)
        return receipt(body, revision) | {'handover_recorded': True}
