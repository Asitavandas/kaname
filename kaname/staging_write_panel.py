"""Read-only panel description for the existing explicitly scoped pilot.

This projection grants no execution authority and never changes the ledger.
The existing authenticated review/create and peer grant gates remain mandatory.
"""
from .connector_jobs import scope_id, JobError
from .connector_registry import RegistryError, digest
from .deployment_candidates import CandidateError
from .rollback_retirements import queue_ledger
from .staging_write_jobs import STAGE, ROLLBACK


def describe(jobs, status, pilot_gpo_id):
    return describe_workflows(jobs, status, pilot_gpo_id)['panel_workflow']


def describe_workflows(jobs, status, pilot_gpo_id):
    result = {'format': 'AuthWireFilesystemPanelV1', 'enabled': False,
              'gpo_id': None, 'worker_ready': False, 'rollback_targets': [],
              'can_apply_gpo': False}
    activation = {'format': 'AuthWireGpoActivationReviewV1', 'enabled': False,
                  'state': 'pilot_unavailable', 'review': None, 'review_sha256': None,
                  'can_apply_gpo': False, 'can_rollback_activation': False}
    response = {'panel_workflow': result, 'gpo_activation_review': activation}
    if pilot_gpo_id is None or pilot_gpo_id != getattr(jobs, 'pilot_gpo_id', None):
        return response
    with jobs.store.connect() as db:
        db.execute('BEGIN')
        if db.execute('SELECT revision FROM state WHERE id=1').fetchone()[0] != status['revision']:
            return response
        try:
            binding_scope = scope_id(jobs._binding(db))
        except (JobError, RegistryError) as error:
            if error.code.endswith('STORE_INVALID'):
                raise
            return response
        ledger = jobs._read(db)
        public = {j['id']: j for j in status['jobs']}
        if set(public) != {j['id'] for j in ledger['jobs']}:
            return response
        undone = {j['target']['stage_receipt']['stage_job_id'] for j in ledger['jobs']
                  if j['operation'] == ROLLBACK and j['state'] == 'completed' and
                  j['result']['outcome'] == 'rolled_back'}
        stages = []
        for job in ledger['jobs']:
            if (job['operation'] != STAGE or job['id'] in undone or job['scope'] != binding_scope or
                    public[job['id']]['state'] != 'completed' or not job['result'] or
                    job['result']['outcome'] != 'staged'):
                continue
            target = job['target']
            if target['scope_target']['gpo_id'] != pilot_gpo_id:
                continue
            stages.append(job)
            result['rollback_targets'].append({
                'stage_job_id': job['id'],
                'candidate_id': target['scope_target']['candidate_id'],
                'staging_preview_sha256': target['preview_record']['PreviewSha256'],
            })
        last = ledger['last_poll']
        result.update(enabled=True, gpo_id=pilot_gpo_id,
                      worker_ready=bool(last and last['scope'] == binding_scope and
                                        0 <= int(jobs.clock()) - last['at'] < 90))
        activation['enabled'] = True
        if not stages:
            activation['state'] = 'stage_required'
        elif len(stages) > 1:
            activation['state'] = 'stage_conflict'
        else:
            _describe_activation(jobs, db, ledger, public, stages[0], status['revision'],
                                 result['worker_ready'], activation)
    return response


def _describe_activation(jobs, db, ledger, public, stage, revision, worker_ready, activation):
    target = stage['target']['scope_target']
    gpo_id = target['gpo_id']
    # A stage result proves package placement only. It cannot establish a live
    # AD link, current endpoint scope, an activation or an activation rollback.
    try:
        current_work = queue_ledger(jobs, db, ledger, stage['target'], STAGE, stage['scope'])
    except JobError as error:
        if error.code != 'STAGING_WRITE_HANDOVER_REQUIRED':
            raise
        activation['state'] = 'staging_attention_required'
        return
    relevant = (j for j in current_work['jobs'] if j['target']['scope_target']['gpo_id'] == gpo_id)
    if any(public[j['id']]['state'] in {'queued', 'leased', 'authorized', 'requires_review'}
           for j in relevant):
        activation['state'] = 'staging_attention_required'
        return
    try:
        current = jobs.previews._target(db, target['candidate_id'])
    except (CandidateError, JobError, RegistryError) as error:
        if error.code.endswith('STORE_INVALID'):
            raise
        current = None
    if current != target:
        activation['state'] = 'package_scope_changed'
        return
    if not worker_ready:
        activation['state'] = 'writer_unavailable'
        return
    review = {'format': 'AuthWireGpoActivationPackageReviewV1',
              'revision': revision, 'gpo_id': gpo_id,
              'candidate_id': target['candidate_id'], 'plan_id': target['plan_id'],
              'plan_version': target['plan_version'], 'manifest_sha256': target['manifest_sha256'],
              'target_count': target['target_count'], 'target_sids_sha256': target['target_sids_sha256'],
              'stage_job_id': stage['id'], 'binding_scope_sha256': stage['scope'],
              'stage_intent_sha256': stage['intent_sha256'],
              'stage_result_sha256': digest(stage['result']),
              'staged_tree_sha256': stage['result']['tree_sha256'],
              'writer_release_id': ledger['last_poll']['release_id']}
    review['scope_read_request'] = {
        'format': 'AuthWireStagedGpoActivationScopeRequestV1',
        'target': target,
        'stage_job_id': stage['id'],
        'stage_result_sha256': review['stage_result_sha256'],
        'staged_tree_sha256': review['staged_tree_sha256'],
        'baseline_inventory_sha256': stage['target']['preview_record']['Preview']['baseline_inventory_sha256'],
    }
    activation.update(state='package_review_available', review=review, review_sha256=digest(review))
