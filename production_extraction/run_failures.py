"""Export recorded terminal failures without repeating requests or dropping rows."""
import json
from pathlib import Path

COLUMNS = ('paper_id', 'stage', 'source_id', 'exception_type', 'message')


def collect_run_failures(root, papers):
    result = []
    root = Path(root)
    def add(pid, stage, value, source):
        if isinstance(value, str): value = {'error': value}
        if not isinstance(value, dict) or value.get('row_validation_errors'): return
        # These are structured scientific-coverage/probe outcomes, not exceptions.
        if value.get('stage') in ('planning_coverage', 'reading_coverage'): return
        if isinstance(value.get('error'), dict) and 'rejected' in value['error']: return
        message = value.get('error') or value.get('message')
        if not message: return
        result.append(dict(paper_id=pid, stage=value.get('stage', stage),
            source_id=value.get('source_id', value.get('source', value.get('job_id', source))),
            exception_type=value.get('exception_type', value.get('error_type', 'not_recorded')),
            message=str(message)))
    for paper in papers:
        pid = paper['paper_id']; folder = root / 'papers' / pid
        for filename in ('metadata_failures.json','bd_failures.json'):
            path=folder/filename
            if path.exists():result.extend(json.loads(path.read_text('utf-8-sig')))
        for kind in ('metadata','bd'):
            path=folder/(kind+'_raw.json')
            if path.exists():result.extend(json.loads(path.read_text('utf-8-sig')).get('errors',[]))
        for filename, stage in (('runner_error.json', 'runner'), ('text_done.json', 'text'), ('vision_done.json', 'vision')):
            path = folder / filename
            if not path.exists(): continue
            record = json.loads(path.read_text(encoding='utf-8-sig'))
            if record.get('error') or ((record.get('exception_type') or record.get('error_type')) and record.get('message')):
                add(pid, stage, record, filename)
            for error in record.get('errors', []): add(pid, stage, error, filename)
        path = folder / 'inventory.json'
        if path.exists():
            inv = json.loads(path.read_text(encoding='utf-8-sig'))
            for warning in inv.get('inventory_warnings', []):
                if warning.get('code') == 'semantic_validator_warning':
                    add(pid, 'inventory_validation', warning, warning.get('details', {}).get('validator', 'inventory'))
    status = root / 'run_status.json'
    if status.exists():
        record = json.loads(status.read_text(encoding='utf-8-sig'))
        if record.get('phase') == 'stopped':
            for paper in papers:
                add(paper['paper_id'], 'runner', {'error': record.get('detail') or record.get('error_type'),
                    'error_type': record.get('error_type', 'not_recorded')}, 'run_status.json')
    # Identical records may be present both at runner and stage level; retain
    # different stages, deduplicate exact repeated receipts only.
    return list({tuple(row[key] for key in COLUMNS): row for row in result}.values())


def failure_status(observations, failures, prior='complete'):
    return ('partial' if observations else 'failed') if failures else prior
