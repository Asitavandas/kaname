"""Verify an archived-stage review against the paired controller ledger.

Reads an isolated pilot database and a Windows review receipt. It does not
create a job, authorize a new stage or change an old job's recorded outcome.
"""
import argparse
import base64
import hashlib
import re
import sqlite3
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kaname.connector_jobs import guid, scope_id
from kaname.connector_registry import SECTION as PAIRING, decode_binding, digest
from kaname.models import strict_json
from kaname.staging_write_jobs import SECTION as LEDGER, ROLLBACK, STAGE


def require(condition, error):
    if not condition:
        raise ValueError(error)


def verify(proof, pairing, ledger, now):
    require(type(proof) is dict and set(proof) == {'format', 'body_base64', 'body_sha256', 'signature'}
            and proof['format'] == 'AuthWireRolledBackStageReviewProofV1', 'REVIEW_FORMAT_REJECTED')
    require(pairing['state'] == 'paired', 'CONNECTOR_NOT_PAIRED')
    require(type(proof['body_base64']) is str and 0 < len(proof['body_base64']) <= 8192 and
            type(proof['signature']) is str and 0 < len(proof['signature']) <= 684, 'REVIEW_SIZE_REJECTED')
    binding = decode_binding(pairing['binding'])
    raw = base64.b64decode(proof['body_base64'], validate=True)
    signature = base64.b64decode(proof['signature'], validate=True)
    sha = hashlib.sha256(raw).hexdigest()
    require(sha == proof['body_sha256'], 'REVIEW_DIGEST_CHANGED')
    key = serialization.load_pem_public_key(binding.public_key_pem)
    frame = ('AUTHWIRE-ROLLED-BACK-STAGE-REVIEW-V1\n' + sha + '\n').encode('ascii')
    key.verify(signature, frame, padding.PKCS1v15(), hashes.SHA256())
    body = strict_json(raw.decode('utf-8'))
    id_fields = ('gpo_id', 'candidate_id', 'stage_job_id', 'rollback_job_id')
    hash_fields = ('binding_scope', 'stage_result_sha256', 'rollback_result_sha256',
                   'stage_ack_sha256', 'rollback_ack_sha256', 'lock_sha256', 'history_head_sha256',
                   'manifest_sha256', 'target_sids_sha256', 'baseline_inventory_sha256', 'fresh_preview_sha256')
    fields = set(id_fields + hash_fields) | {'format', 'stage_slot', 'rollback_slot', 'target_count',
                                            'observed_at', 'read_only', 'lock_retained', 'can_stage', 'can_apply_gpo'}
    require(type(body) is dict and set(body) == fields and body['format'] == 'AuthWireRolledBackStageReviewV1' and
            all(guid(body[n]) for n in id_fields) and body['stage_job_id'] != body['rollback_job_id'] and
            all(type(body[n]) is str and re.fullmatch('[a-f0-9]{64}', body[n]) for n in hash_fields) and
            all(type(body[n]) is str and re.fullmatch('[0-9]{6}', body[n]) for n in ('stage_slot', 'rollback_slot')) and
            0 < int(body['stage_slot']) < int(body['rollback_slot']) and
            body['read_only'] is True and body['lock_retained'] is True and
            body['can_stage'] is False and body['can_apply_gpo'] is False, 'REVIEW_BODY_REJECTED')
    scope = scope_id(binding)
    require(body['binding_scope'] == scope and type(body['observed_at']) is int and
            0 <= now - body['observed_at'] < 90, 'REVIEW_SCOPE_OR_FRESHNESS_REJECTED')
    jobs = ledger['jobs']
    stages = [j for j in jobs if j['id'] == body['stage_job_id']]
    rollbacks = [j for j in jobs if j['id'] == body['rollback_job_id']]
    require(len(stages) == len(rollbacks) == 1, 'REVIEW_JOB_IDENTITY_REJECTED')
    stage, rollback = stages[0], rollbacks[0]
    for job, operation, outcome, result_hash in (
        (stage, STAGE, 'staged', body['stage_result_sha256']),
        (rollback, ROLLBACK, 'rolled_back', body['rollback_result_sha256']),
    ):
        require(job['scope'] == scope and job['operation'] == operation and job['state'] == 'completed' and
                job['result']['outcome'] == outcome and digest(job['result']) == result_hash,
                'REVIEW_JOB_OUTCOME_CHANGED')
    target = stage['target']['scope_target']
    require(rollback['target']['scope_target'] == target and
            rollback['target']['stage_receipt']['stage_job_id'] == stage['id'] and
            rollback['target']['stage_receipt']['staged_tree_sha256'] == stage['result']['tree_sha256'] and
            rollback['target']['stage_receipt']['complete_journal_sha256'] == stage['result']['journal_sha256'] and
            all(body[n] == target[n] for n in ('gpo_id', 'candidate_id', 'manifest_sha256', 'target_sids_sha256', 'target_count')) and
            type(body['target_count']) is int and 1 <= body['target_count'] <= 512 and
            body['baseline_inventory_sha256'] == stage['target']['preview_record']['Preview']['baseline_inventory_sha256'],
            'REVIEW_ROLLBACK_PREDECESSOR_CHANGED')
    lock = {'format': 'AuthWireWriteGpoLockV1', 'job_id': stage['id'], 'intent_sha256': stage['intent_sha256']}
    require(digest(lock) == body['lock_sha256'], 'REVIEW_LOCK_OWNER_CHANGED')
    return body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('proof', type=Path)
    args = parser.parse_args()
    require(args.proof.stat().st_size <= 10000, 'REVIEW_FILE_SIZE_REJECTED')
    proof = strict_json(args.proof.read_text(encoding='utf-8'))
    with sqlite3.connect(args.database.resolve().as_uri() + '?mode=ro', uri=True) as database:
        database.execute('BEGIN')
        def read(name):
            rows = database.execute('SELECT payload FROM runtime_settings WHERE name=?', (name,)).fetchall()
            require(len(rows) == 1, 'REVIEW_LEDGER_MISSING')
            return strict_json(rows[0][0])
        pairing, ledger = read(PAIRING), read(LEDGER)
    body = verify(proof, pairing, ledger, int(time.time()))
    import json
    print(json.dumps({'verified': True, 'review': body}, separators=(',', ':')))


if __name__ == '__main__':
    main()
