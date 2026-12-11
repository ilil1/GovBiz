"""Fixed in-image inspection shared by migration and cutover verification."""

# Executed only in the verified Ops image. User content remains in-process;
# callers receive only aggregate SHA-256 and counts.
STATE_CODE = r"""
import hashlib, json
from django.db import connection
from apps.evaluations.models import EvaluationRun
from apps.evaluations.services import read_result
from apps.evaluations.reviews import review_material
from apps.evaluations.recovery import recovery_state

def digest_json(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str,
                     separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()

def result_hash(operation, run):
    try:
        return ['ok', digest_json(operation(run))]
    except Exception as error:
        return ['error', type(error).__name__]

def visible_result(run):
    evaluation_id, summary, _unused_html, comparison = read_result(run)
    return {'evaluation_id': evaluation_id, 'summary': summary, 'comparison': comparison}

def cutover_runs():
    found = {}
    for run in EvaluationRun.objects.order_by('id'):
        record = {'status': run.status}
        if run.status == 'COMPLETED':
            record['result'] = result_hash(visible_result, run)
            record['review_material'] = result_hash(review_material, run)
        elif run.status in {'FAILED', 'CRASHED', 'CANCELLED', 'RESULT_ERROR'}:
            record['recovery'] = result_hash(recovery_state, run)
        found[str(run.id)] = record
    return found

def cutover_budget_checksums():
    from apps.evaluations import models
    names = ('EvaluationBudget', 'EvaluationBudgetReservation', 'EvaluationBudgetCall',
             'EvaluationPreservedUsage', 'EvaluationLegacyUsage', 'EvaluationUsageCorrection',
             'EvaluationDailyBudget', 'EvaluationDailyBudgetChange', 'EvaluationBudgetChange',
             'EvaluationBudgetCleanup')
    result = {}
    with connection.cursor() as cursor:
        for name in names:
            table = getattr(models, name)._meta.db_table
            if not table.replace('_', '').isalnum():
                raise ValueError('Invalid budget table')
            cursor.execute('CHECKSUM TABLE `' + table + '`')
            row = cursor.fetchone()
            if not row or row[1] is None:
                raise ValueError('Budget checksum unavailable')
            result[table] = row[1]
    return result

def cutover_state():
    runs = cutover_runs()
    value = {'runs': runs, 'budget_checksums': cutover_budget_checksums()}
    return {'state_sha256': digest_json(value), 'runs': len(runs),
            'completed': sum(row['status'] == 'COMPLETED' for row in runs.values())}
"""
