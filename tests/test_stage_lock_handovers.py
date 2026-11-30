import base64
import copy
import hashlib
import unittest
import uuid

from kaname import rollback_retirements as rr
from kaname import stage_lock_handovers as handovers
from kaname.connector_jobs import JobError
from kaname.connector_registry import digest
from kaname.staging_write_jobs import ROLLBACK, SECTION, STAGE
from kaname.staging_write_panel import describe_workflows
from kaname.store import ConflictError

from . import test_rollback_retirements as retirements


class StageLockHandoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        retirements.RollbackRetirementTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        retirements.RollbackRetirementTests.tearDownClass()

    def setUp(self):
        self.previous = retirements.RollbackRetirementTests()
        self.addCleanup(self.previous.doCleanups)
        self.previous.setUp()
        self.fixture = f = self.previous.f
        jobs = self.jobs = f.jobs
        self.actor = f.actor
        jobs.record_reconciliation(self.previous.confirmed(), self.actor)
        self.stage_id = self.previous.offer['target']['stage_receipt']['stage_job_id']
        f.enqueue(f.value(ROLLBACK, self.stage_id))
        rollback = jobs.poll(f.proof())
        result = f.result(rollback, f.authorize(rollback))
        ack = jobs.complete(f.proof('RESULT', result))
        self.rollback_id = rollback['job_id']
        accepted = {'format': 'AuthWireRollbackResultAcceptedV1', 'job_id': self.rollback_id,
                    'body_sha256': digest(result), 'request_id': ack['request_id'], 'ack': ack}
        with f.store.connect() as db:
            stage = next(j for j in jobs._read(db)['jobs'] if j['id'] == self.stage_id)
        self.proposed = stage['target']
        lock = {'format': 'AuthWireWriteGpoLockV1', 'job_id': self.stage_id, 'intent_sha256': stage['intent_sha256']}
        raw = rr.canonical(lock)
        body = {'format': 'AuthWireRolledBackStageLockReleaseV1', 'binding_scope': stage['scope'],
                'gpo_id': stage['target']['scope_target']['gpo_id'], 'stage_job_id': self.stage_id,
                'rollback_job_id': self.rollback_id, 'stage_intent_sha256': stage['intent_sha256'],
                'stage_result_sha256': digest(stage['result']), 'rollback_result_sha256': digest(result),
                'rollback_ack_sha256': digest(accepted), 'lock_bytes_sha256': hashlib.sha256(raw).hexdigest(),
                'baseline_sha256': stage['target']['preview_record']['Preview']['baseline_inventory_sha256'],
                'sealed_at': f.now}
        self.value = {'expected_revision': f.store.snapshot()['revision'], 'decision': handovers.DECISION,
                      'handover': {'release': retirements.sign(f.private, body, handovers.DOMAIN),
                                   'historical_lock': base64.b64encode(raw).decode('ascii'),
                                   'rollback_accepted': accepted}}

    def gate(self, target=None):
        with self.fixture.store.connect() as db:
            ledger = self.jobs._read(db)
            scope = self.value['handover']['release']['Body']['binding_scope']
            eligible = rr.queue_ledger(self.jobs, db, ledger, target or self.proposed, STAGE, scope)
            return eligible, self.jobs._busy(eligible, target or self.proposed, STAGE, scope, self.fixture.now)

    def saved_jobs(self):
        with self.fixture.store.connect() as db:
            return db.execute('SELECT payload FROM runtime_settings WHERE name=?', (SECTION,)).fetchone()[0]

    def confirm(self):
        review = self.jobs.review_reconciliation(self.value, self.actor)
        return self.value | {'acknowledge': handovers.ACK, 'review_hash': review['review_hash']}

    def test_requires_signed_review_then_allows_only_a_separately_approved_stage(self):
        original = self.saved_jobs()
        with self.assertRaisesRegex(JobError, 'HANDOVER_REQUIRED'):
            self.gate()
        confirmation = self.confirm()
        with self.assertRaisesRegex(JobError, 'REVIEW_CHANGED'):
            self.jobs.record_reconciliation(confirmation, str(uuid.uuid4()))
        receipt = self.jobs.record_reconciliation(confirmation, self.actor)
        self.assertEqual(receipt, self.jobs.record_reconciliation(confirmation, self.actor))
        self.assertFalse(receipt['authority_renewed'])
        self.assertFalse(receipt['can_apply_gpo'])
        self.assertEqual(original, self.saved_jobs())
        eligible, busy = self.gate()
        self.assertFalse(busy)
        self.assertTrue({self.stage_id, self.rollback_id} <= {j['id'] for j in eligible['jobs']})
        self.assertNotIn(self.previous.offer['job_id'], {j['id'] for j in eligible['jobs']})
        self.fixture.refresh_preview()
        next_stage = self.fixture.enqueue()
        self.assertNotIn(next_stage['job_id'], {self.stage_id, self.rollback_id, self.previous.offer['job_id']})
        self.assertTrue(self.gate()[1])

    def test_tampering_signature_baseline_lock_or_ack_stays_closed(self):
        for part in ('signature', 'baseline', 'historical_lock', 'rollback_accepted'):
            with self.subTest(part=part):
                value = copy.deepcopy(self.value)
                proof = value['handover']
                if part == 'signature':
                    proof['release'] = retirements.sign(self.fixture.other, proof['release']['Body'], handovers.DOMAIN)
                elif part == 'baseline':
                    proof['release']['Body']['baseline_sha256'] = '1' * 64
                    proof['release'] = retirements.sign(self.fixture.private, proof['release']['Body'], handovers.DOMAIN)
                elif part == 'historical_lock':
                    proof[part] = base64.b64encode(b'{}').decode('ascii')
                else:
                    proof[part]['ack']['can_apply_gpo'] = True
                with self.assertRaises(JobError):
                    self.jobs.review_reconciliation(value, self.actor)
        with self.assertRaisesRegex(JobError, 'HANDOVER_REQUIRED'):
            self.gate()

    def test_stale_review_or_missing_result_audit_cannot_unlock(self):
        confirmation = self.confirm()
        with self.fixture.store.connect() as db:
            self.jobs.ops._audit(db, 'other_setting_changed', self.value['expected_revision'])
        with self.assertRaises(ConflictError):
            self.jobs.record_reconciliation(confirmation, self.actor)
        with self.fixture.store.connect() as db:
            db.execute('DROP TRIGGER audit_no_delete')
            db.execute('DELETE FROM audit WHERE event=?', (f'staging_write_result:{self.rollback_id}:rolled_back',))
        self.value['expected_revision'] += 1
        with self.assertRaises(JobError):
            self.confirm()

    def test_record_without_its_audit_fails_closed(self):
        self.jobs.record_reconciliation(self.confirm(), self.actor)
        with self.fixture.store.connect() as db:
            db.execute('DROP TRIGGER audit_no_delete')
            db.execute("DELETE FROM audit WHERE event LIKE 'staging_write_lock_handover:%'")
        with self.assertRaisesRegex(JobError, 'HANDOVER_STORE_INVALID'):
            self.gate()

    def test_verified_predecessor_allows_successor_review_and_rollback(self):
        self.jobs.record_reconciliation(self.confirm(), self.actor)
        self.fixture.refresh_preview()
        offer, _, _ = self.fixture.finish_stage()
        gpo = offer['target']['scope_target']['gpo_id']
        self.jobs.pilot_gpo_id = gpo

        def activation():
            status = self.jobs.status()
            return describe_workflows(self.jobs, status, gpo)['gpo_activation_review']

        available = activation()
        self.assertEqual('package_review_available', available['state'])
        self.assertEqual(offer['job_id'], available['review']['stage_job_id'])
        self.assertFalse(available['can_apply_gpo'])
        old_id = self.previous.offer['job_id']
        self.assertEqual('requires_review', next(job['state'] for job in self.jobs.status()['jobs'] if job['id'] == old_id))

        rollback = self.fixture.enqueue(self.fixture.value(ROLLBACK, offer['job_id']))
        self.assertNotEqual(self.rollback_id, rollback['job_id'])
        self.assertEqual('staging_attention_required', activation()['state'])
        new_offer = self.jobs.poll(self.fixture.proof())
        auth = self.fixture.authorize(new_offer)
        unresolved = self.fixture.result(new_offer, auth, outcome='requires_review', reason='OUTCOME_UNKNOWN',
            filesystem_effects='unconfirmed', journal_sha256='', tree_sha256='')
        self.jobs.complete(self.fixture.proof('RESULT', unresolved))
        self.assertEqual('staging_attention_required', activation()['state'])
        with self.assertRaisesRegex(JobError, 'GPO_BUSY'):
            self.fixture.enqueue(self.fixture.value(ROLLBACK, offer['job_id']))
