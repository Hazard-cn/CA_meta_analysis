"""Build the frozen, source-blind Part C packet locally; never call a provider."""
import argparse
import json
import random
import shutil
from collections import defaultdict
from pathlib import Path

from part_c_common import (COORD_PARTS, SOC_TIER1, TIER1_ARM, TIER2_ARM,
                           read_csv, read_json, reconcile, sha256, value_from_csv,
                           write_csv, write_json)

MANUAL_VOCAB = {
    'tillage_category': 'NT RT CT other unclear',
    'soil_inversion': 'yes no partial unclear',
    'residue_management': 'retained_surface incorporated stubble_only removed burned grazed mixed none not_reported unclear',
    'rotation_temporal': 'yes no unclear', 'cover_crop_present': 'yes no unclear',
    'intercrop_present': 'yes no unclear', 'mineral_pk_applied': 'yes no unclear',
    'weed_control_method': 'mechanical herbicide mixed none not_reported',
    'cointerventions_balanced': 'yes no partly unclear',
    'soc_metric_type': 'concentration stock change rate relative_index',
    'carbon_pool': 'bulk_soil aggregate_fraction particle_size_fraction labile_fraction',
    'carbon_form': 'organic_c total_c_carbonate_free total_c_calcareous_or_unknown som',
    'analysis_method': 'dry_combustion wet_oxidation wet_oxidation_corrected loss_on_ignition other not_reported',
    'stock_method': 'fixed_depth esm not_applicable not_reported',
    'bd_basis': 'arm_specific common not_applicable not_reported',
}
UNITS = {'tillage_depth_cm': 'cm', 'tillage_passes_yr': 'passes/year',
         'residue_retained_pct': '% residue mass', 'residue_cover_pct': '% surface cover',
         'residue_amount_mg_ha': 'Mg/ha', 'organic_amendment_mg_ha': 'Mg/ha',
         'cycle_length_years': 'years', 'n_by_crop': 'list of crop and kg mineral N/ha per crop per cycle'}

PROMPT = '''# Frozen Part C checker prompt

Work independently, paper by paper. Set CHECKER to your assigned identity: gpt,
gemini or claude. All checkers receive the identical packet. Read only this prompt,
FIELD_DEFINITIONS.md, your paper's packet and its PDF, page images, text layers and
stored crops. Never read another checker's folder, original sheets, Part B, diagnosis
reports, routing, locks or the user workbook. Do not use extraction evidence quotes,
cited pages, provenance or flags. Do not use other models or external sources.

The supplied values are hypotheses to check. For each item, read the PDF and return
exactly one answer. A group must be checked for EVERY listed member, including its
label and experiment context. Use member_overrides when members differ. Keep the
parent answer and record each differing member; never silently split the group.
Comparison members include treatment/control arm IDs and their reported labels.
SOC-metric members include outcome_name_reported (the inventory's outcome_metric),
soil_depth_top_cm, soil_depth_bottom_cm and unit_reported. Missing structured depth
values remain null. Site members include site_name and experiment_ids, linked by
the inventory's site arm IDs and each arm's experiment ID. This identifying context
comes only from structured inventory fields; no checked SOC descriptor is added.
Coordinates include the printed string, decimal conversion, precision and geocode.
Check the source and arithmetic; when geocode validation is impossible from this
packet, use cannot_tell. Do not invent external geographic verification.
For BD check the numeric value and its arm, depth, year, unit and table cell context.
Stored crop coordinates identify the cell, not a prior correctness judgment.
For a table-presence item, compare that table with ALL supplied extracted BD rows:
ok means no additional reported BD value is missing; wrong/correct_value=yes means
additional BD is present but absent from the supplied rows. not_in_paper means that
BD is not reported in the table, with sections searched. An unreadable table is
cannot_tell. Blank source placeholders are preserved and do not assert absence.
For the season-arm item, determine whether the named entries are treatment arms or
season labels: a supported correction is treatment_arms or season_labels; do not
make eligibility decisions.

Statuses: ok (confirm the extracted value); wrong (supply correct_value);
not_in_paper (not reported; give sections_searched); should_be_unclear (the source
cannot support a definite value); cannot_tell (abstain with available evidence).
correct_value MUST occur if and only if status=wrong, including within overrides.
Use exact vocabulary tokens from the definitions. Keep missing distinct from zero,
unclear, not applicable and unreadable. Never recommend scientific decisions.

Every answer needs a 1-based PHYSICAL PDF page, a specific section/table/figure/cell
location, and a verbatim quote of at most 40 whitespace-delimited words. Quotes are
checked in that page's text layer after case, whitespace, hyphen and ligature
normalization. For not_in_paper also give sections_searched and quote relevant text
from a searched section; the quote establishes where you searched, not proof of
global absence. If the needed text has no usable text-layer counterpart, still
report honestly; validation will mark it invalid and route it to the user. Do not
alter the text layer, fabricate a quote, or use disconnected tokens as one quote.

Write answers/<CHECKER>/<paper_id>.json (relative to the packet root):
{"paper_id":"...","checker":"...","answers":[
 {"item_id":"...","status":"ok","physical_page":1,"location":"Methods",
  "quote":"Verbatim source text","member_overrides":[]}
]}
Optional sections_searched is an array of strings (required for not_in_paper).
A member override is {"entity_id":"...","status":"wrong","correct_value":...,
 "physical_page":1,"location":"...","quote":"..."}; it follows the same rules.
For wrong use the item value's JSON shape (number, token, string, list or coordinate
object). BD corrections may instead be an object naming the corrected context
fields (mean_value, arm_id, soil_depth_top_cm, soil_depth_bottom_cm,
measurement_year, unit_reported). Never add a recommendation or confidence score.

For each decision evidence prompt in the paper packet, supply only direct quotes,
pages and locations, plus sections searched. Do not choose or recommend an option.
Write evidence/<CHECKER>/<paper_id>.json:
{"paper_id":"...","checker":"...","evidence":[
 {"decision_id":"...","quotes":[{"physical_page":1,"location":"Methods",
 "quote":"Verbatim source text of at most 40 words"}],"sections_searched":[]}
]}
Use an empty quotes array plus sections_searched if no usable evidence is found.
Write evidence=[] for a paper with no decision prompts. Keep evidence for different
experiments separate. Do not write verified or verify_all, change data, adjudicate
eligibility/independence/estimands, or compare answers. Locking and routing are
performed after your independent answers are complete.

Routing is fixed: only valid 3/3 confirmations without member overrides are labelled
model_3of3_unverified. Every correction (including unanimous ones), split,
abstention, invalid or missing answer, or override goes to the user. No model
consensus proves source accuracy. The definitions below are frozen for all papers.
'''


def definitions(code_root, output):
    variables = read_csv(code_root/'codebook/variable_codebook.csv')
    vocabs = read_csv(code_root/'codebook/controlled_vocabulary.csv')
    fields = set(TIER1_ARM + TIER2_ARM + SOC_TIER1 + COORD_PARTS + ('analysis_method', 'country', 'admin1', 'cointerventions_balanced', 'latitude', 'longitude', 'coordinate_precision', 'mean_value', 'unit_reported', 'n', 'n_unit'))
    selected = [r for r in variables if r['variable'] in fields]
    specs = {}
    for field in fields:
        rows = [r for r in selected if r['variable'] == field]
        allowed = next((r['allowed_values_or_range'].split('|') for r in rows if '|' in r['allowed_values_or_range']), [])
        if field in MANUAL_VOCAB:
            allowed = MANUAL_VOCAB[field].split()
        specs[field] = {'allowed_values': allowed, 'unit': UNITS.get(field, next((r['unit'] for r in rows if r['unit']), '')),
                        'value_kind': 'token' if allowed else ('number' if field in UNITS and field != 'n_by_crop' else 'string')}
    manual = (code_root/'docs/CODING_MANUAL.md').read_text(encoding='utf-8-sig')
    if 'Version 1.4' not in manual:
        raise ValueError('Wrong coding manual version')  # raise-class: input_integrity
    sections = manual[manual.index('## 3.'):manual.index('## 9.')]
    text = '# Frozen field definitions\n\nVerbatim excerpts from Coding Manual v1.4 sections 3-8.\n\n' + sections
    text += '\n## Codebook v1.7 variable definitions (verbatim records)\n\n'
    for row in selected:
        text += '```json\n' + json.dumps(row, ensure_ascii=False) + '\n```\n'
    text += '\n## Codebook v1.7 controlled vocabulary (verbatim records)\n\n'
    for row in vocabs:
        text += '```json\n' + json.dumps(row, ensure_ascii=False) + '\n```\n'
    text += '\nThe v5.11 approved manual vocabularies supply newly added fields and residue values; the codebook is preserved verbatim. See Part B contract authority and frozen plan, not inferred values.\n'
    (output/'FIELD_DEFINITIONS.md').write_text(text, encoding='utf-8')
    write_json(output/'FIELD_SPECS.json', specs)
    (output/'CHECKER_PROMPT.md').write_text(PROMPT, encoding='utf-8')
    return specs


def identifying_context(entity, entity_id, inventory):
    """Explicit identifier allowlists; never infer context from source prose."""
    arms = {a['arm_id']: a for a in inventory['treatment_arms']}
    if entity == 'comparisons':
        comparison = next(c for c in inventory['comparisons'] if c['comparison_id'] == entity_id)
        treatment = arms[comparison['treatment_arm_id']]
        control = arms[comparison['control_arm_id']]
        return {'treatment_arm_id': treatment['arm_id'],
                'treatment_arm_label_reported': treatment['arm_label_reported'],
                'control_arm_id': control['arm_id'],
                'control_arm_label_reported': control['arm_label_reported']}
    if entity == 'soc_metrics':
        metric = next(m for m in inventory['metric_registry'] if m['metric_id'] == entity_id)
        return {'outcome_name_reported': metric['outcome_metric'],
                'soil_depth_top_cm': metric.get('soil_depth_top_cm'),
                'soil_depth_bottom_cm': metric.get('soil_depth_bottom_cm'),
                'unit_reported': metric['unit_reported']}
    if entity == 'sites':
        site = next(s for s in inventory['site_registry'] if s['site_id'] == entity_id)
        return {'site_name': site['site_name'],
                'experiment_ids': sorted({arms[a]['experiment_id'] for a in site['arm_ids']})}
    return {}


def plan_crosswalk(pilot, mapping, seed):
    rng = random.Random(seed)
    crosswalk, items, selections, inventories = [], [], [], {}
    groups = {}
    for paper_id, source_id in sorted(mapping.items()):
        inventory = read_json(pilot/'papers'/source_id/'inventory.json')
        inventories[paper_id] = inventory
        arms = {a['arm_id']: a for a in inventory['treatment_arms']}
        metadata = read_csv(pilot/'check'/f'metadata_{paper_id}.csv')
        returned = sorted({r['entity_id'] for r in metadata if r['entity'] == 'arms' and arms[r['entity_id']].get('metadata_status') == 'available'})
        omitted = {r['entity_id'] for r in metadata if r['entity'] == 'arms' and arms[r['entity_id']].get('metadata_status') == 'metadata_entity_missing'}
        if set(arms) != set(returned) | omitted:
            raise ValueError('Arm metadata state not covered by frozen partition')  # raise-class: input_integrity
        sampled_arm = rng.choice(returned)
        metrics = sorted({r['entity_id'] for r in metadata if r['entity'] == 'soc_metrics'})
        sampled_metric = rng.choice(metrics) if metrics else None
        selections.append({'paper_id': paper_id, 'source_id': source_id, 'returned_arm_count': len(returned), 'arm_id': sampled_arm, 'soc_metric_id': sampled_metric})
        missing_rows = []
        for sheet_kind in ('metadata', 'coordinates', 'bd'):
            filename = f'{sheet_kind}_{paper_id}.csv'
            for number, row in enumerate(read_csv(pilot/'check'/filename), 1):
                row_id = f'{filename}:{number}'
                entity, field = row.get('entity', 'bd'), row.get('field', '')
                entity_id = row.get('entity_id') or row.get('arm_observation_id') or row.get('source_region_id')
                if sheet_kind == 'coordinates':
                    category = 'coordinates'
                elif sheet_kind == 'bd':
                    category = 'bd_values' if row['row_type'] == 'extracted_bd' else ('soc_presence' if metrics else 'not_applicable')
                elif entity == 'arms' and entity_id in omitted:
                    category = 'entity_missing'
                elif field in TIER1_ARM + SOC_TIER1 + ('country', 'admin1', 'cointerventions_balanced'):
                    category = 'tier1'
                elif field in COORD_PARTS:
                    category = 'coordinate_parts'
                elif field in ('crop_sequence', 'other_differences'):
                    category = 'evidence_only'
                elif (entity == 'arms' and field in TIER2_ARM) or (entity == 'soc_metrics' and field == 'analysis_method'):
                    category = 'tier2_sample' if entity_id in (sampled_arm, sampled_metric) else 'tier2_not_assessed'
                else:
                    raise ValueError('Unpartitioned metadata row ' + row_id)  # raise-class: input_integrity
                checked = category in ('tier1', 'coordinates', 'bd_values', 'soc_presence', 'tier2_sample')
                cross = {'row_id': row_id, 'sheet': filename, 'data_row': number, 'paper_id': paper_id,
                         'entity': entity, 'entity_id': entity_id, 'field': field, 'category': category, 'item_id': ''}
                crosswalk.append(cross)
                if category == 'entity_missing':
                    missing_rows.append(cross)
                if not checked:
                    continue
                key = (paper_id, field, row.get('value')) if category == 'tier1' else (row_id,)
                if key not in groups:
                    item = {'item_id': f'{paper_id}-I{sum(i["paper_id"] == paper_id for i in items)+1:03}',
                            'paper_id': paper_id, 'source_id': source_id, 'category': category,
                            'entity': entity, 'entity_id': entity_id, 'field': field, 'row_ids': [],
                            'members': [], 'extracted_value': value_from_csv(row.get('value', ''))}
                    groups[key] = item
                    items.append(item)
                    # Only this explicit whitelist crosses from pipeline sheets to checker packets.
                    if category == 'coordinates':
                        item.update(field='coordinates', extracted_value={k: value_from_csv(row[k]) for k in ('printed_string', 'latitude', 'longitude', 'coordinate_precision', 'geocode_candidates')}, value_kind='coordinates', unit='decimal degrees WGS84', allowed_values=['exact', 'site_centroid', 'approximate'])
                    elif category == 'bd_values':
                        item.update(field='bulk_density', extracted_value=value_from_csv(row['mean_value']), unit=row['unit_reported'], value_kind='number', allowed_values=[])
                        item['bd_context'] = {k: value_from_csv(row[k]) for k in ('arm_id', 'experiment_id', 'soil_depth_top_cm', 'soil_depth_bottom_cm', 'measurement_year', 'season_label', 'unit_reported', 'source_row_index', 'source_column_index', 'source_region_id')}
                        item['bd_context']['arm_label_reported'] = arms[row['arm_id']]['arm_label_reported']
                        item['bd_table'] = source_id + '/' + row['source_region_id']
                    elif category == 'soc_presence':
                        item.update(field='bd_present_but_not_extracted', extracted_value=row['bd_present_but_not_extracted'], table_region_id=row['source_region_id'], allowed_values=['yes', 'no', 'unclear'], value_kind='token', unit='')
                item = groups[key]
                item['row_ids'].append(row_id)
                cross['item_id'] = item['item_id']
                member = {'entity_id': entity_id}
                if entity == 'arms':
                    member.update(arm_id=entity_id, arm_label_reported=arms[entity_id]['arm_label_reported'], experiment_id=arms[entity_id]['experiment_id'])
                else:
                    member.update(identifying_context(entity, entity_id, inventory))
                item['members'].append(member)
        if missing_rows:
            item = {'item_id': f'{paper_id}-SEASON', 'paper_id': paper_id, 'source_id': source_id,
                    'category': 'season_arm', 'entity': 'arms', 'entity_id': '', 'field': 'entity_role',
                    'row_ids': [r['row_id'] for r in missing_rows],
                    'members': [{'entity_id': a, 'arm_id': a, 'arm_label_reported': arms[a]['arm_label_reported']} for a in sorted(omitted)],
                    'extracted_value': '', 'allowed_values': ['treatment_arms', 'season_labels', 'unclear'], 'unit': '', 'value_kind': 'token',
                    'question': 'Are these treatment arms or season labels?'}
            items.append(item)
            for row in missing_rows:
                row['item_id'] = item['item_id']
    reconciliation = reconcile(crosswalk, items)
    return crosswalk, items, selections, inventories, reconciliation


def build(pilot, diagnosis, code_root, output, config):
    import fitz
    output = Path(output)
    if (output/'PACKET_MANIFEST.json').exists():
        raise ValueError('Refusing to overwrite a frozen packet')  # raise-class: input_integrity
    mapping = {p['production_id']: p['paper_id'] for p in read_json(pilot/'wave_manifest.json')['papers']}
    crosswalk, items, selection, inventories, reconciliation = plan_crosswalk(pilot, mapping, config['tier2_seed'])
    output.mkdir(parents=True, exist_ok=True)
    specs = definitions(code_root, output)
    cell_map = read_json(diagnosis/'observations/cell_mapping.json')
    decision_prompts = config['decision_prompts']
    paper_packets = []
    input_hashes = {}
    for p in sorted((pilot/'check').glob('*.csv')):
        input_hashes[str(p)] = sha256(p)
    for paper_id, source_id in sorted(mapping.items()):
        folder = output/'papers'/paper_id
        folder.mkdir(parents=True, exist_ok=True)
        source = pilot/'papers'/source_id
        bundle = read_json(source/'source_bundle.json')
        pdf = Path(bundle['pdf_path'])
        if sha256(pdf) != bundle['pdf_sha256']:
            raise ValueError('Frozen PDF integrity failure ' + paper_id)  # raise-class: input_integrity
        for p in (source/'inventory.json', source/'source_bundle.json', pdf):
            input_hashes[str(p)] = sha256(p)
        shutil.copyfile(pdf, folder/'paper.pdf')
        pages = []
        with fitz.open(pdf) as document:
            for page_number, page in enumerate(document, 1):
                text = page.get_text('text')
                if not text.strip():
                    raise ValueError(f'Missing page text: {paper_id} page {page_number}')  # raise-class: input_integrity
                page_file = f'page_{page_number:03}'
                (folder/(page_file+'.txt')).write_text(text, encoding='utf-8')
                image = page.get_pixmap(dpi=150, alpha=False)
                image.save(folder/(page_file+'.png'))
                if image.width < 1 or image.height < 1:
                    raise ValueError('Empty page image')  # raise-class: input_integrity
                pages.append({'physical_page': page_number, 'text_file': page_file+'.txt', 'image_file': page_file+'.png', 'width': image.width, 'height': image.height, 'dpi': 150})
        own = [i for i in items if i['paper_id'] == paper_id]
        crops = []
        for table, loc in cell_map.items():
            if table.split('/')[0] != source_id:
                continue
            region = table.split('/')[1]
            image_path = diagnosis/'source_views'/f'{source_id}_{region}.png'
            shutil.copyfile(image_path, folder/(region+'.png'))
            input_hashes[str(image_path)] = sha256(image_path)
            # Deliberately omit visual_cells and every diagnosis/conclusion field.
            clean = {k: loc[k] for k in ('row_bands', 'column_bands', 'row_labels', 'column_labels')}
            clean.update(table_region_id=region, physical_page=int(region.split('_')[0][1:]), coordinate_system='PDF points, top-left origin', crop_file=region+'.png')
            crops.append(clean)
        for item in own:
            if item['category'] in ('tier1', 'tier2_sample'):
                item.update(specs[item['field']])
            if item['category'] == 'bd_values':
                ctx = item['bd_context']
                loc = cell_map[item['bd_table']]
                item['cell_location'] = {'row_index': ctx['source_row_index'], 'column_index': ctx['source_column_index'],
                                         'row_band': loc['row_bands'][str(ctx['source_row_index'])],
                                         'column_band': loc['column_bands'][str(ctx['source_column_index'])],
                                         'physical_page': int(ctx['source_region_id'].split('_')[0][1:]),
                                         'crop_file': ctx['source_region_id']+'.png'}
            elif item['category'] == 'soc_presence':
                item['extracted_bd_rows'] = [{'item_id': i['item_id'], 'mean_value': i['extracted_value'], **i['bd_context']} for i in own if i['category'] == 'bd_values']
        packet = {'paper_id': paper_id, 'source_id': source_id, 'title': inventories[paper_id]['paper']['title'],
                  'pdf_path': str(pdf), 'pdf_file': 'paper.pdf', 'pdf_sha256': bundle['pdf_sha256'],
                  'page_count': len(pages), 'pages': pages, 'bd_crops': crops, 'items': own,
                  'decision_prompts': [d for d in decision_prompts if d['paper_id'] == paper_id]}
        write_json(folder/'items.json', packet)
        paper_packets.append((folder/'items.json').relative_to(output).as_posix())
        print(f'{paper_id}: {len(own)} items, {len(pages)} pages', flush=True)
    input_hashes[str(diagnosis/'observations/cell_mapping.json')] = sha256(diagnosis/'observations/cell_mapping.json')
    for p in (code_root/'docs/CODING_MANUAL.md', code_root/'codebook/variable_codebook.csv', code_root/'codebook/controlled_vocabulary.csv'):
        input_hashes[str(p)] = sha256(p)
    write_csv(output/'CROSSWALK.csv', crosswalk, list(crosswalk[0]))
    write_json(output/'TIER2_SAMPLE.json', {'seed': config['tier2_seed'], 'algorithm': 'Python random.Random; sorted papers, sorted returned arms then sorted SOC metrics; choice arm then metric per paper', 'selections': selection})
    write_json(output/'RECONCILIATION.json', reconciliation)
    write_json(output/'DECISIONS.json', config['decisions'])
    write_json(output/'PACKET_INPUTS.json', {'hashes': input_hashes, 'plan': config['plan']})
    immutable = ['CHECKER_PROMPT.md', 'FIELD_DEFINITIONS.md', 'FIELD_SPECS.json', 'CROSSWALK.csv', 'TIER2_SAMPLE.json', 'RECONCILIATION.json', 'DECISIONS.json', 'PACKET_INPUTS.json']
    files = {rel: sha256(output/rel) for rel in immutable}
    files.update({p.relative_to(output).as_posix(): sha256(p) for p in sorted((output/'papers').rglob('*')) if p.is_file()})
    write_json(output/'PACKET_MANIFEST.json', {'schema_version': 1, 'plan': config['plan'], 'paper_packets': paper_packets, 'files': dict(sorted(files.items())), 'identical_packet_for': ['gpt', 'gemini', 'claude'], 'mutable_outputs_excluded': ['answers/', 'evidence/', 'locks/', 'routing/', 'tests/', 'T1_REPORT.md'], 'source_accuracy_verified': False, 'analysis_ready': False})
    return reconciliation


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('pilot', 'diagnosis', 'code-root', 'output', 'config'):
        parser.add_argument('--'+arg, required=True, type=Path)
    args = parser.parse_args()
    build(args.pilot, args.diagnosis, args.code_root, args.output, read_json(args.config))
