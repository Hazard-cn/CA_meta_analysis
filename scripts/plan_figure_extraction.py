"""Build an auditable work queue from declared figure positions, without filling data.

Routing is a declaration from source review, not an automatic image classifier.
This tool never estimates missing values, rewrites core tables, or certifies a
paper as complete. Run it after the page/panel/position census and after edits.
"""
from __future__ import annotations
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

from path_safety import new_directory

QUEUE_FIELDS = 'position_id,panel_id,series_id,context_id,route,mean_capture,mean_action,uncertainty_action,arm_observation_id,source_locator,evidence_image,review_status,notes'.split(',')
ROUTES = {'graph_only', 'text_table_direct', 'conflict', 'pending', 'out_of_scope'}


def build_work_queue(positions):
    """Preserve every real position; never infer a curve/year/depth Cartesian grid."""
    result, seen = [], set()
    for position in positions:
        pid = position.get('position_id', '')
        if not pid or pid in seen:
            raise ValueError('Every position must have a nonempty unique position_id')
        seen.add(pid)
        route = position.get('route', '')
        if route not in ROUTES:
            raise ValueError(f'{pid}: invalid route; review source identity before routing')
        capture = position.get('mean_capture', '')
        if route == 'conflict':
            action = 'retain_conflict_for_review'
        elif route == 'pending':
            action = 'resolve_identity_or_source'
        elif route == 'out_of_scope':
            action = 'document_exclusion'
        elif route == 'text_table_direct':
            action = 'verify_and_link_text_table'
        elif capture == 'printed':
            action = 'transcribe_and_verify_figure_label'
        elif capture in {'digitized', 'unavailable'}:
            action = 'verify_coordinate_reading' if position.get('bundle_dir') and position.get('point_id') else 'inspect_and_digitize_coordinates'
        else:
            action = 'resolve_identity_or_source'
        uncertainty = position.get('uncertainty_capture', '')
        uncertainty_action = {'printed': 'verify_printed_uncertainty', 'digitized': 'verify_error_bar_independently',
                              'unavailable': 'retain_unknown_or_unreadable_error', 'not_reported': 'retain_not_reported',
                              'not_applicable': 'document_not_applicable'}.get(uncertainty, 'review_error_definition')
        row = {field: position.get(field, '') for field in QUEUE_FIELDS}
        row.update(mean_action=action, uncertainty_action=uncertainty_action)
        result.append(row)
    return result


def create_queue(input_dir, output_dir):
    from validate_extraction import read_csv, validate_paper
    from visual_extraction_contract import VISUAL_HEADERS
    input_dir = Path(input_dir).resolve(strict=True)
    header, positions, issues = read_csv(input_dir / 'visual_value_positions.csv')
    if header != VISUAL_HEADERS['visual_value_positions']:
        issues.append('visual_value_positions header differs from the visual contract')
    if issues:
        raise ValueError('; '.join(issues))
    queue = build_work_queue(positions)
    validation = validate_paper(input_dir, Path(__file__).resolve().parents[1] / 'codebook')
    output = new_directory(output_dir, inputs=[input_dir, Path(__file__).resolve().parents[1]])
    with (output / 'figure_work_queue.csv').open('x', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=QUEUE_FIELDS, lineterminator='\n')
        writer.writeheader(); writer.writerows(queue)
    summary = {'input_dir': str(input_dir), 'positions': len(queue),
               'mean_actions': dict(Counter(row['mean_action'] for row in queue)),
               'uncertainty_actions': dict(Counter(row['uncertainty_action'] for row in queue)),
               'validation_errors': len(validation['errors']), 'validation_blockers': len(validation['blockers']),
               'source_accuracy_verified': False, 'analysis_ready': False,
               'boundary': 'Counts describe declared figure positions, not observations, independent units, completed digitization, or a source audit. Missing census entries remain validation blockers.'}
    for name, value in [('queue_summary.json', summary), ('validation.json', validation)]:
        with (output / name).open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2); stream.write('\n')
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-dir', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(create_queue(args.input_dir, args.output_dir), ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f'Figure queue stopped: {exc}\n')


if __name__ == '__main__':
    main()
