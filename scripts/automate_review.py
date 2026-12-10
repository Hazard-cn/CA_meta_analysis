"""Audit independent revisions and optionally apply exact reviewed bindings.

Use prepare_revision.py first. This never launches a model or supplies a new
independent reading. New output folders and new auxiliary files are exclusive.
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path
from automation_contract import apply_reviewed_updates, csv_rows
from nonmean_adapter import build_registry, validate_registry
from path_safety import new_directory
from validate_extraction import validate_paper
from digitize_xy_points import validate_bundle


def write_new(path, obj):
    with Path(path).open('x', encoding='utf8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def geometry_audit(folder):
    positions = folder / 'visual_value_positions.csv'
    if not positions.exists():
        return []
    result = []
    for name in sorted({r.get('bundle_dir', '') for r in csv_rows(positions)} - {''}):
        bundle = (folder / name).resolve()
        if not bundle.is_relative_to(folder.resolve()) or not bundle.is_dir():
            result.append({'bundle_dir': name, 'errors': ['missing or escaping frozen bundle'], 'points': 0})
            continue
        errors = validate_bundle(bundle)
        rows = csv_rows(bundle / 'generic_values.csv') if (bundle / 'generic_values.csv').exists() else []
        result.append({'bundle_dir': name, 'errors': errors, 'points': len(rows),
                       'boundary': 'Reproduces existing pixels/calibration only; no independent reading or source identity approval.'})
    return result


def unmapped_queue(folder):
    groups = defaultdict(list)
    for row in csv_rows(folder / 'arm_observations.csv'):
        if not row.get('outcome_id'):
            key = tuple(row.get(f, '') for f in ('outcome_name_reported', 'outcome_metric', 'unit_reported', 'measurement_method'))
            groups[key].append({'record_id': row['arm_observation_id'],
                                'source_pdf_page': row.get('source_pdf_page', ''),
                                'table_figure_id': row.get('table_figure_id', '')})
    return {'automatic_id_assignment': False, 'source_accuracy_verified': False,
            'groups': [{'name': k[0], 'metric': k[1], 'unit': k[2], 'method': k[3], 'records': v} for k, v in sorted(groups.items())]}


def run(directories, output, apply=False):
    directories = [Path(p).resolve(strict=True) for p in directories]
    if len({p.name for p in directories}) != len(directories):
        raise ValueError('paper folders must be unique')
    # Guard every target before the first mutation.
    if apply:
        for folder in directories:
            provenance = json.loads((folder / 'revision_provenance.json').read_text(encoding='utf8'))
            if Path(provenance['source_directory']).resolve() == folder or not (folder / 'baseline').is_dir():
                raise ValueError('independent revision required')
            target = folder / 'structured_nonmean_results.json'
            if target.exists() and validate_registry(folder):
                raise ValueError('existing registry differs; create another revision instead of overwriting')
    out = new_directory(output, inputs=directories)
    summary = {'release_version': '2.8.2', 'mode': 'reviewed_bindings_and_existing_geometry',
               'new_model_extraction': False, 'new_independent_reading': False,
               'source_accuracy_verified': False, 'analysis_ready': False, 'papers': []}
    for folder in directories:
        changes = apply_reviewed_updates(folder) if apply else {'applied_fields': 0, 'mode': 'read_only'}
        registry = build_registry(folder)
        target = folder / 'structured_nonmean_results.json'
        if apply and registry['records'] and not target.exists():
            write_new(target, registry)
        geometry = geometry_audit(folder)
        validation = validate_paper(folder)
        write_new(out / (folder.name + '.json'), validation)
        write_new(out / (folder.name + '_automation.json'), {'changes': changes, 'nonmean': registry, 'geometry': geometry})
        write_new(out / (folder.name + '_unmapped.json'), unmapped_queue(folder))
        summary['papers'].append({'paper_id': folder.name, 'applied_fields': changes['applied_fields'],
                                  'structured_nonmean': sum(r['typed_result'] is not None for r in registry['records']),
                                  'unparsed_nonmean': sum(r['typed_result'] is None for r in registry['records']),
                                  'geometry_bundles': len(geometry), 'geometry_points': sum(r['points'] for r in geometry),
                                  'geometry_errors': sum(len(r['errors']) for r in geometry),
                                  'errors': len(validation['errors']), 'blockers': len(validation['blockers']),
                                  'validation_mode': validation['validation_mode'],
                                  'structure_valid': validation['structure_valid'], 'extraction_complete': validation['extraction_complete']})
        print(folder.name, 'errors', len(validation['errors']), 'geometry errors', sum(len(r['errors']) for r in geometry), flush=True)
    write_new(out / 'summary.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision-dir', action='append', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--apply-reviewed', action='store_true')
    args = parser.parse_args()
    summary = run(args.revision_dir, args.output_dir, args.apply_reviewed)
    return 2 if any(p['errors'] or p['geometry_errors'] for p in summary['papers']) else 0


if __name__ == '__main__':
    raise SystemExit(main())
