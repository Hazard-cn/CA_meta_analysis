"""RESCOPE1: read-only article-scope overlay and offline SCORE2 rescoring.

Run with python -B -m extraction_v6.rescope_article. All outputs are confined
to reports/v6_dev30_pilot_20261130/rescope1. No provider modules are used.
"""
import csv
import hashlib
import json
import math
import random
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from . import score_dev30 as shared

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'reports/v6_dev30_pilot_20261130/rescope1'
CLASSES = ('in_strict', 'in_broad_joint', 'out_same_tillage', 'out_nt_vs_rt',
           'out_pretreatment', 'out_reference_or_crop', 'out_outcome', 'unclear')
FOUR = shared.CORE[:4]
ASSESSED = {'model_2of2_unverified', 'spot_checked', 'rule_resolved'}
MISSING = {'', 'none', 'null', 'unclear', 'unknown', 'not reported', 'not applicable', 'other'}
INPUTS = {}


def norm(value):
    s = unicodedata.normalize('NFKC', str('' if value is None else value)).casefold()
    return re.sub(r'\s+', ' ', s.translate(str.maketrans({'–': '-', '—': '-', '−': '-', '_': ' '}))).strip()


def known(value):
    return value is not None and norm(value) not in MISSING


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    path = Path(path).resolve()
    INPUTS[str(path)] = digest(path)
    return json.loads(path.read_text(encoding='utf-8-sig'))


def save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')


# Reviewed generic dictionary. Bare paper-specific codes (T, NF, PB, etc.)
# deliberately have no globally invented meaning; their inventories resolve them.
LABEL_DICTIONARY = {
    'NT': r'\b(?:nt|zt)\b|\b(?:no|zero)[ -]?(?:till(?:age|ed|ing)?|tilled)\b|\bdirect seed(?:ing|er)?\b',
    'RT': r'\b(?:rt|mt)\b|\b(?:reduced|minimum|minimal)[ -]?(?:till(?:age|ed|ing)?|tilled)\b|\b(?:chisel|ridge|strip|grubber)\b',
    'CT': r'\bct\b|\b(?:conventional|traditional|maximum)[ -]?(?:till(?:age|ed|ing)?|tilled)\b|\b(?:mouldboard|moldboard|plough|plow)\b',
    'retained': r'\+\s*r\b|\b(?:residue|straw)[ -]?(?:retention|retained)\b|\bretained (?:on |at )?(?:the )?surface\b',
    'removed': r'-\s*r\b|\b(?:residue|straw)[ -]?(?:removal|removed)\b',
    'rotation': r'\brot\b|\bcrop rotation\b|\brotated\b',
    'monoculture': r'\bmono\b|\bmonoculture\b|\bcontinuous (?:maize|corn|wheat|rice|cotton)\b',
    'pretreatment': r'pre[ -]?(?:treatment|tillage)|\bbaseline\b|\binitial point\b|before (?:the )?(?:treatment|tillage)',
    'noncropped': r'\bnative (?:vegetation|forest|grassland|pasture)\b|\badjacent.*reference\b|^(?:grass|pasture|forest)$',
}
TARGET = re.compile(r'\b(?:wheat|maize|corn|rice|barley|oats?|soybeans?|sorghum|millets?|rye|triticale|teff|peas?|beans?|chickpeas?|lentils?|cowpeas?|mung\s*beans?|pigeon\s*peas?|cereals?)\b')
NON_TARGET = re.compile(r'\b(?:peanut|groundnut|cotton|rapeseed|rape|canola|mustard|potato|sugar\s*beet|alfalfa|pasture|grass|native vegetation)\b')
CROP_ALIASES = {'zea mays': 'maize', 'triticum aestivum': 'wheat', 'triticum durum': 'wheat',
                'oryza sativa': 'rice', 'glycine max': 'soybean', 'hordeum vulgare': 'barley',
                'cicer arietinum': 'chickpea', 'garbanzo': 'chickpea', 'sweetcorn': 'maize'}


def crop_norm(value):
    t = norm(value)
    for old, new in CROP_ALIASES.items(): t = re.sub(r'\b' + re.escape(old) + r'\b', new, t)
    return t


def label_states(label):
    t = norm(label)
    signed_label = unicodedata.normalize('NFKC', str(label)).translate(str.maketrans({'–': '-', '−': '-'}))
    # Full operational definitions outrank an ambiguous abbreviation such as CT.
    full_nt = bool(re.search(r'\b(?:no|zero)[ -]?till|\bdirect seed', t))
    full_rt = bool(re.search(r'\b(?:reduced|minimum|minimal)[ -]?till|\b(?:chisel|ridge|strip|grubber)\b', t))
    full_ct = bool(re.search(r'\b(?:conventional|traditional|maximum)[ -]?till|\b(?:mouldboard|moldboard)\b', t))
    types = {v for v, present in [('NT', full_nt), ('RT', full_rt), ('CT', full_ct)] if present}
    if not types:
        types = {v for v in ('NT', 'RT', 'CT') if re.search(LABEL_DICTIONARY[v], t)}
    # A delimiter before a suffix-signed factor is not its sign. Leave the
    # meaning of that code to the paper's structured management records.
    retained = bool(re.search(r'\+\s*R\b(?![+-])', signed_label) or re.search(r'\b(?:residue|straw)[ -]?(?:retention|retained)\b|\bretained (?:on |at )?(?:the )?surface\b', t))
    removed = bool(re.search(r'-\s*R\b(?![+-])', signed_label) or re.search(r'\b(?:residue|straw)[ -]?(?:removal|removed)\b', t))
    # K/R is meaningful only as a separate factorial residue token beside a
    # recognized tillage token. A bare R, or an R in a crop/rotation code, is not.
    if types and re.search(r'(?:^|,)\s*K\s*(?:,|$)', signed_label): retained = True
    if types and re.search(r'(?:^|,)\s*R\s*(?:,|$)', signed_label): removed = True
    rotation = bool(re.search(LABEL_DICTIONARY['rotation'], t))
    mono = bool(re.search(LABEL_DICTIONARY['monoculture'], t))
    return {'tillage': next(iter(types)) if len(types) == 1 else None,
            'residue': 'retained' if retained and not removed else 'removed' if removed and not retained else None,
            'rotation': 'yes' if rotation and not mono else 'no' if mono and not rotation else None}


def tillage(value):
    return {'nt': 'NT', 'no tillage': 'NT', 'no till': 'NT', 'zero tillage': 'NT',
            'rt': 'RT', 'reduced noninversion': 'RT', 'reduced non inversion': 'RT',
            'reduced tillage': 'RT', 'minimum tillage': 'RT',
            'ct': 'CT', 'conventional inversion': 'CT', 'conventional tillage': 'CT'}.get(norm(value))


def residue(value):
    return {'retained surface': 'retained', 'retained': 'retained', 'incorporated': 'retained',
            'removed': 'removed', 'none': 'absent', 'burned': 'burned', 'grazed': 'grazed'}.get(norm(value))


def boolean(value):
    if value is True or norm(value) in ('yes', 'true'): return 'yes'
    if value is False or norm(value) in ('no', 'false'): return 'no'
    return None


def label_key(value):
    """Normalize redundant generic tillage names, preserving factor/sign tokens."""
    t = norm(value)
    for pattern, replacement in [
        (r'\b(?:no|zero)[ -]?tillage\b|\b(?:no|zero)[ -]?till\b', 'nt'),
        (r'\b(?:conventional|traditional) tillage\b', 'ct'),
        (r'\b(?:reduced|minimum) tillage\b', 'rt'),
        (r'\bzt\b', 'nt'), (r'\bmt\b', 'rt')]:
        t = re.sub(pattern, replacement, t)
    t = re.sub(r'[(),;]', ' ', t)
    t = re.sub(r'\b(nt|rt|ct)\s+\1\b', r'\1', t)
    return re.sub(r'\s+', ' ', t).strip()


def extra_value(field, value):
    if field == 'crop_establishment_method':
        # A tillage name in an establishment field is redundant, not a separate
        # planting intervention. Do not compare arbitrary prose as categories.
        t = norm(value)
        if re.search(r'transplant', t): return 'transplanted'
        if re.search(r'direct seed|direct sow', t): return 'direct_seeded'
        return None
    if field == 'weed_control_method':
        t = norm(value)
        if t in ('herbicide', 'chemical'): return 'chemical'
        if t in ('mechanical', 'manual', 'hand hoeing'): return t
        return None
    return value if known(value) else None


def compact_record(record):
    keep = ('arm_id', 'experiment_id', 'arm_label_reported', 'tillage_category', 'metadata', 'management',
            'reference_plot', 'arm_estimand_type', 'marginal_over_factors', 'contrast_type',
            'cointerventions_balanced', 'common_management_explicitly_reported', 'components_changed',
            'comparison_id', 'treatment_arm_id', 'control_arm_id', 'provenance', 'metadata_provenance')
    return {k: record[k] for k in keep if k in record}


class Catalog:
    """Semantic label links; generated IDs are only local inventory lookups.

    Tier-1 resolutions linked to the v5 inventory are reusable semantic evidence
    for either version. Equal IDs across versions are never used as a link.
    """
    def __init__(self, inventories, logs):
        self.inventories = inventories
        self.tier = defaultdict(list)
        for row in logs:
            if row.get('kind') == 'metadata' and row.get('resolution') is not None:
                for member in ([row['member_id']] if row.get('member_id') else row.get('members', [])):
                    self.tier[row['paper_id'], row['entity'], member, row['field']].append(row)

    def matching_arms(self, pid, version, label, arm_id=None, experiment_id=None):
        inv = self.inventories.get((version, pid), {})
        rows = inv.get('treatment_arms', [])
        if arm_id:
            selected = [a for a in rows if a.get('arm_id') == arm_id]
            if selected: return selected, 'local_arm_id'
        exact = [a for a in rows if norm(a.get('arm_label_reported')) == norm(label)]
        if not exact:
            exact = [a for a in rows if label_key(a.get('arm_label_reported')) == label_key(label)]
        if not exact and '(' in str(label):
            prefix = label_key(str(label).split('(', 1)[0].strip())
            exact = [a for a in rows if label_key(a.get('arm_label_reported')) == prefix]
        if not exact:
            exact = [a for a in rows if shared.arms_match({'treatment_label': label},
                     {'treatment_label': a.get('arm_label_reported', '')}, 'treatment_label')]
        if experiment_id:
            narrower = [a for a in exact if a.get('experiment_id') == experiment_id]
            if narrower: exact = narrower
        return exact, 'semantic_label'

    def tier_values(self, pid, entity, records, field):
        evidence = []
        for record in records:
            rid = record.get('arm_id' if entity == 'treatment_arms' else 'comparison_id')
            for row in self.tier.get((pid, entity, rid, field), []):
                evidence.append({'source': 'resolved_tier1', 'item_id': row['item_id'],
                                 'value': row['resolution'].get('value'), 'label': row.get('label'),
                                 'resolution': row['resolution']})
        return evidence

    def arm(self, pid, version, label, arm_id=None, experiment_id=None):
        primary, link = self.matching_arms(pid, version, label, arm_id, experiment_id)
        old, _ = self.matching_arms(pid, 'v5_11', label,
                                  arm_id if version == 'v5_11' else None,
                                  experiment_id if version == 'v5_11' else None)
        fallback_version = 'v6' if version == 'v5_11' else 'v5_11'
        fallback, _ = self.matching_arms(pid, fallback_version, label)
        source_rows = primary or old or fallback
        states = label_states(label)
        evidence = {'label': label, 'dictionary': states, 'link': link,
                    'inventory_records': [compact_record(a) for a in source_rows],
                    'v5_semantically_linked_records': [compact_record(a) for a in old], 'fields': {}}
        out = {}
        for f, key, converter in [('tillage_category', 'tillage', tillage),
                                  ('residue_management', 'residue', residue),
                                  ('rotation_temporal', 'rotation', boolean)]:
            tiers = self.tier_values(pid, 'treatment_arms', old, f)
            raw = tiers or [{'source': version if primary else ('v5_11' if old else fallback_version),
                            'value': a.get('metadata', {}).get(f, a.get(f)),
                            'arm_id': a.get('arm_id')} for a in source_rows]
            values = {converter(e['value']) for e in raw} - {None}
            # Missing resolutions do not assert equality. Contradictory resolved
            # values never fall back to the dictionary.
            out[key] = next(iter(values)) if len(values) == 1 else None
            if len(values) > 1: out[key + '_conflict'] = True
            if not values:
                lower = {converter(a.get(f)) for a in source_rows} - {None}
                if len(lower) == 1 and not tiers: out[key] = next(iter(lower))
                if not out[key]: out[key] = states[key]
            evidence['fields'][key] = raw
            if states[key] and out[key] and states[key] != out[key]:
                evidence.setdefault('dictionary_disagreements', []).append(key)
        # Extra management is compared only if explicitly present on both arms.
        out['extra'] = {}
        for field in ('n_fertilizer_kg_ha', 'annual_mineral_n_kg_ha', 'irrigation_regime',
                      'warming_delta_c', 'organic_amendment_type', 'organic_amendment_mg_ha',
                      'weed_control_method', 'crop_establishment_method'):
            vals = [extra_value(field, a.get('metadata', {}).get(field, a.get('management', {}).get(field))) for a in source_rows]
            vals = [v for v in vals if v is not None]
            if not vals:
                vals = [extra_value(field, a.get('metadata', {}).get(field, a.get('management', {}).get(field))) for a in old]
                vals = [v for v in vals if v is not None]
            unique = {json.dumps(v, sort_keys=True) for v in vals}
            if len(unique) == 1: out['extra'][field] = vals[0]
        out['reference_plot'] = any(a.get('reference_plot') is True for a in source_rows)
        out['reference_plot'] |= any(re.search(LABEL_DICTIONARY['noncropped'], norm(a.get(k, '')))
                                     for a in source_rows for k in ('tillage_name_reported', 'tillage_definition', 'arm_label_reported'))
        out['arm_ids'] = [a.get('arm_id') for a in primary]
        out['old_ids'] = [a.get('arm_id') for a in old]
        out['experiments'] = sorted({a.get('experiment_id') for a in (old or source_rows) if a.get('experiment_id')})
        factors = [sorted(norm(v) for v in a.get('marginal_over_factors', []) or []) for a in source_rows]
        out['marginal_factors'] = factors[0] if factors and all(f == factors[0] for f in factors) else []
        out['evidence'] = evidence
        return out

    def comparison(self, pid, version, a, b):
        old = [c for c in self.inventories.get(('v5_11', pid), {}).get('comparisons', [])
               if c.get('treatment_arm_id') in a['old_ids'] and c.get('control_arm_id') in b['old_ids']]
        local = [c for c in self.inventories.get((version, pid), {}).get('comparisons', [])
                 if c.get('treatment_arm_id') in a['arm_ids'] and c.get('control_arm_id') in b['arm_ids']]
        rows = local + [c for c in old if c not in local]
        tiers = self.tier_values(pid, 'comparisons', old, 'cointerventions_balanced')
        entries = tiers or [{'source': version if local else 'v5_11',
                            'value': c.get('metadata', {}).get('cointerventions_balanced', c.get('cointerventions_balanced'))}
                           for c in rows]
        vals = {norm(e['value']) for e in entries if known(e['value'])}
        balanced = next(iter(vals)) if len(vals) == 1 else None
        if balanced == 'true': balanced = 'yes'
        if balanced == 'false': balanced = 'no'
        return {'balanced': balanced, 'balanced_conflict': len(vals) > 1,
                'contrast_types': sorted({c.get('contrast_type', '') for c in rows}),
                'common_management': any(c.get('common_management_explicitly_reported') is True for c in rows),
                'other_differences': sorted({v for c in rows for v in c.get('metadata', {}).get('other_differences', []) or []}),
                'evidence': entries, 'records': [compact_record(c) for c in rows]}


def outcome_group(pair):
    d = shared.descriptor(pair)
    if d['outcome_domain'] == 'Yield': return 'grain_yield'
    if d['outcome_domain'] == 'SOC' and d['carbon_pool'] == 'bulk_soil': return 'bulk_SOC'
    return 'others'


def classify(pair, catalog, version='v5_11'):
    pid = pair['paper_id']
    labels = [pair.get(s + '_label', pair.get(s + '_arm_label', '')) for s in ('treatment', 'control')]
    a, b = [catalog.arm(pid, version, label, pair.get(s + '_arm_id'), pair.get('experiment_id'))
            for s, label in zip(('treatment', 'control'), labels)]
    comp = catalog.comparison(pid, version, a, b)
    desc = shared.descriptor(pair)
    inv = catalog.inventories.get((version, pid)) or catalog.inventories.get(('v5_11', pid), {})
    study = pair.get('study_design_class') or inv.get('paper', {}).get('study_design_class')
    crop = pair.get('crop', pair.get('crop_name', '')) or ''
    ev = {'treatment': a, 'control': b, 'comparison': comp, 'study_design_class': study,
          'crop': crop, 'descriptor': desc}
    def result(cls, reason):
        return {'class': cls, 'reason': reason, 'outcome_group': outcome_group(pair),
                'treatment_label': labels[0], 'control_label': labels[1], 'evidence': ev}
    temporal = ' '.join(str(pair.get(k) or '') for k in ('timepoint', 'year_or_season', 'season'))
    explicit_pre = re.search(r'pre[ -]?(?:treatment|tillage)|\binitial point\b|before (?:the )?(?:treatment|tillage)', norm(' '.join(labels) + ' ' + temporal))
    baseline_level = 'baseline' in norm(temporal) and not re.search(r'\bto\b|\brate\b|\bchange\b|\bsince\b', norm(temporal))
    if explicit_pre or baseline_level or pair.get('is_baseline_zero') is True:
        return result('out_pretreatment', 'explicit pretreatment/baseline split')
    if any(re.search(LABEL_DICTIONARY['noncropped'], norm(x)) for x in labels) or a['reference_plot'] or b['reference_plot']:
        return result('out_reference_or_crop', 'non-cropped reference arm')
    if known(study) and norm(study) not in ('field experiment', 'field trial', 'on farm experiment', 'field study'):
        return result('out_reference_or_crop', 'non-field study or survey design')
    crop_text, _ = shared.sampled_crop(crop)
    crop_text = crop_norm(crop_text)
    if NON_TARGET.search(crop_text) and not TARGET.search(crop_text):
        return result('out_reference_or_crop', 'explicit non-target sampled crop')
    domain, metric, pool = desc['outcome_domain'], desc['outcome_metric'], desc['carbon_pool']
    if domain not in ('Yield', 'SOC', 'MBC', 'SWC', 'CE/SCE/CO2', 'Cost', 'NUE', 'WUE', 'Runoff'):
        return result('unclear' if domain == 'unresolved' else 'out_outcome', 'outcome outside article list or unresolved')
    raw_outcome = norm(pair.get('outcome_metric') or pair.get('outcome') or '')
    explicit_fraction = re.search(r'fraction|bound|aggregate|(?:clay|silt|sand)[ -]associated', raw_outcome)
    if domain == 'SOC' and (pool not in ('bulk_soil', 'unclear', '') or metric in ('bulk_density', 'soc_relative_index') or explicit_fraction):
        return result('out_outcome', 'SOC fraction/bound C or ancillary non-SOC metric')
    if domain == 'SWC' and metric in ('WFPS', 'signed_water_depletion'):
        return result('out_outcome', 'excluded water-filled pore space or signed depletion')
    if domain == 'Yield' and re.search(r'straw|stover|biomass|equivalent', norm(pair.get('outcome_metric', pair.get('outcome', '')))):
        return result('out_outcome', 'not actual grain yield')
    ta, tb = a['tillage'], b['tillage']
    if 'tillage' in a['marginal_factors'] and a['marginal_factors'] == b['marginal_factors']:
        return result('out_same_tillage', 'both arms marginalize the same tillage factor; no tillage contrast')
    if ta and tb and ta == tb:
        return result('out_same_tillage', 'same tillage class; RR/CR/other contrasts are not article contrasts')
    if {ta, tb} == {'NT', 'RT'}:
        return result('out_nt_vs_rt', 'no-till versus reduced-till lacks conventional control')
    if ta not in ('NT', 'RT') or tb != 'CT':
        return result('unclear', 'unresolved tillage or reversed CA/control direction; values never flipped')
    if any(a.get(k + '_conflict') or b.get(k + '_conflict') for k in ('tillage', 'residue', 'rotation')):
        return result('unclear', 'conflicting structured arm metadata')
    if desc['mapping_status'] == 'conflict' or (domain == 'SOC' and pool != 'bulk_soil'):
        return result('unclear', 'conflicting outcome mapping or unresolved bulk SOC identity')
    if not known(study): return result('unclear', 'field status not resolved')
    # A soil observation during crop fallow is not a permanent non-cropped
    # reference. Use the explicit experiment sequence only for blank/fallow crop.
    if not TARGET.search(crop_text):
        seq = [s for e in inv.get('experiments', []) for s in e.get('crop_sequence', []) or []]
        if not seq:
            seq = [s for arm in a['evidence']['inventory_records'] + b['evidence']['inventory_records']
                   for s in arm.get('management', {}).get('crop_sequence', []) or []]
        ev['crop_sequence_fallback'] = seq
        if not seq or not all(TARGET.search(crop_norm(s)) or norm(s) == 'fallow' for s in seq):
            return result('unclear', 'target crop not resolved')
    if TARGET.search(crop_text) and NON_TARGET.search(crop_text):
        return result('unclear', 'sampled crop mixes target and non-target crops')
    extras = [k for k in a['extra'].keys() & b['extra'].keys() if norm(a['extra'][k]) != norm(b['extra'][k])]
    ev['explicit_other_management_differences'] = sorted(extras)
    diffs = [k for k in ('residue', 'rotation') if a[k] and b[k] and a[k] != b[k]]
    same = [k for k in ('residue', 'rotation') if a[k] and b[k] and a[k] == b[k]]
    if a['marginal_factors'] and a['marginal_factors'] == b['marginal_factors']:
        for key, terms in [('residue', {'residue', 'residue management'}), ('rotation', {'rotation', 'cropping system'})]:
            if not a[key] and not b[key] and set(a['marginal_factors']) & terms:
                same.append(key)
    ev['component_differences'] = diffs
    ev['component_equalities'] = same
    # A resolved explicit balance judgement certifies otherwise comparable
    # management, including unreported component states, but cannot override
    # explicit differences in fertilizer, irrigation, warming, or amendments.
    material = extras
    if material: return result('unclear', 'additional non-RR/CR management differences: ' + ','.join(material))
    if comp['balanced_conflict']: return result('unclear', 'conflicting resolved balance judgements')
    if comp['balanced'] == 'yes':
        if diffs: return result('unclear', 'balanced comparison contradicts explicit RR/CR difference')
        return result('in_strict', 'explicit balanced-management comparison; no RR/CR difference')
    if extras or set(comp['other_differences']) - {'crop', 'rotation', 'residue'}:
        return result('unclear', 'other-management differences not established as RR/CR only')
    # For a crossed factorial comparison absent from the saved comparison list,
    # explicit equal N, irrigation and weed-management fields within the same
    # experiment can establish the otherwise-similar background. This does not
    # assume equality from two missing fields or from mere label similarity.
    same_extra = {k for k in a['extra'].keys() & b['extra'].keys() if norm(a['extra'][k]) == norm(b['extra'][k])}
    direct_management = bool(set(a['experiments']) & set(b['experiments'])) and \
        bool(same_extra & {'n_fertilizer_kg_ha', 'annual_mineral_n_kg_ha'}) and \
        {'irrigation_regime', 'weed_control_method'} <= same_extra
    ev['direct_management_equality'] = sorted(same_extra) if direct_management else []
    if not (comp['common_management'] or direct_management):
        return result('unclear', 'otherwise similar management not established')
    if diffs and all(a[k] and b[k] for k in ('residue', 'rotation')):
        return result('in_broad_joint', 'explicit RR/CR difference and common-management evidence')
    if len(same) == 2 and comp['balanced'] not in ('no', 'partly'):
        return result('in_strict', 'same resolved RR/CR states and common-management evidence')
    return result('unclear', 'RR/CR status or management balance remains unresolved')


def in_scope(row, variant):
    return row['class'] == 'in_strict' or variant == 'broad' and row['class'] == 'in_broad_joint'


def slot_metric(rows, fields, primary=True):
    rows = [dict(r, status='unknown') if primary and r.get('values_label') not in ASSESSED else r
            for r in rows if r['field'] in fields]
    c = Counter(r['status'] for r in rows)
    m = shared.metric(c['correct'], c['correct'] + c['wrong'], c['unknown'],
                      'matched in-scope numeric slots; both-missing excluded; ' + ('dual/spot/rule bases' if primary else 'all resolved bases'))
    m['both_missing'] = c['both_missing']
    m['missing_candidate_slots'] = sum(r['status'] == 'wrong' and r.get('actual') is None and r.get('reference') is not None for r in rows)
    m['numeric_disagreements'] = sum(r['status'] == 'wrong' and r.get('actual') is not None and r.get('reference') is not None for r in rows)
    return m


def summarize(score, pairs, refs, ro, co, io, variant, group=None):
    selected_refs = [r for r in refs if in_scope(ro[r['id']], variant) and (not group or ro[r['id']]['outcome_group'] == group)]
    ref_ids = {r['id'] for r in selected_refs}
    candidate_ids = {i for i, p in enumerate(pairs) if in_scope(co[p['pair_id']], variant)
                     and (not group or co[p['pair_id']]['outcome_group'] == group)}
    # Slice the full SCORE2 graph. Removing out-of-scope competitors must not
    # manufacture mutually unique matches or silently change matcher semantics.
    matches = {rid: i for rid, i in score['matches'].items() if rid in ref_ids and i in candidate_ids}
    included = {r['id'] for r in selected_refs if r['included']}
    valid_ids = included & matches.keys()
    prec_rows = []
    for i in sorted(candidate_ids):
        row = score['precision_rows'][i]
        valid = [rid for rid in row['valid_reference_ids'] if rid in included]
        bad = [rid for rid in row['invalid_reference_ids'] if rid in io and in_scope(io[rid], variant)
               or rid in ro and in_scope(ro[rid], variant)]
        verdict = 'valid' if valid and not bad else 'invalid' if bad and not valid else 'unknown'
        prec_rows.append({'candidate_index': i, 'pair_id': pairs[i]['pair_id'], 'verdict': verdict,
                          'valid_reference_ids': valid, 'invalid_reference_ids': bad})
    counts = Counter(r['verdict'] for r in prec_rows)
    precision = shared.metric(counts['valid'], counts['valid'] + counts['invalid'], counts['unknown'],
                              'in-scope candidates; unmatched/ambiguous candidates unknown')
    precision['counts'] = dict(counts)
    scalar_rows = [r for r in score['matched_scalar_rows'] if r['reference_id'] in valid_ids and r['field'] in FOUR]
    four = slot_metric(scalar_rows, FOUR)
    per_pair = []
    byref = {r['id']: r for r in refs}
    for rid in sorted(valid_ids):
        index = matches[rid]
        rr = [r for r in scalar_rows if r['reference_id'] == rid]
        primary = [dict(r, status='unknown') if r.get('values_label') not in ASSESSED else r for r in rr]
        status = ('wrong' if any(r['status'] == 'wrong' for r in primary) else
                  'correct' if len(primary) == 4 and all(r['status'] == 'correct' for r in primary) else 'unknown')
        means = {r['field']: r for r in rr if r['field'].endswith('mean_standard')}
        vals = [means.get(k, {}).get(v) for v in ('actual', 'reference') for k in FOUR[:2]]
        delta = None
        log_reason = 'unresolved/nonpositive means or incompatible units'
        if len(means) == 2 and all(r['status'] != 'unknown' for r in means.values()) and all(v is not None and v > 0 for v in vals):
            delta = (math.log(vals[0]) - math.log(vals[1])) - (math.log(vals[2]) - math.log(vals[3]))
            log_reason = None
        per_pair.append({'reference_id': rid, 'pair_id': pairs[index]['pair_id'], 'candidate_index': index,
                         'four_numeric_fields_status': status, 'delta_lnRR': delta,
                         'lnRR_within_0_02': abs(delta) <= .02 if delta is not None else None,
                         'lnRR_unassessed_reason': log_reason, 'values_label': byref[rid]['values_label'],
                         'field_defects': score['match_details'][rid]['field_defects']})
    pc = Counter(r['four_numeric_fields_status'] for r in per_pair)
    log_rows = [r for r in per_pair if r['delta_lnRR'] is not None]
    scope_rows = [co[p['pair_id']] for p in pairs if not group or co[p['pair_id']]['outcome_group'] == group]
    return {'scope': variant, 'outcome_group': group or 'all', 'candidate_count': len(candidate_ids),
            'reference_scope_count': len(selected_refs),
            'recall': shared.metric(len(valid_ids), len(included), 0, 'included frozen references classified in scope'),
            'in_scope_unresolved_reference_claims': sum(not r['included'] and not r.get('invalid') for r in selected_refs),
            'precision': precision, 'out_of_scope_candidates': sum(r['class'].startswith('out_') or variant == 'strict' and r['class'] == 'in_broad_joint' for r in scope_rows),
            'unclear_candidates': sum(r['class'] == 'unclear' for r in scope_rows),
            'matched_means_n': four,
            'matched_means': slot_metric(scalar_rows, FOUR[:2]), 'matched_n': slot_metric(scalar_rows, FOUR[2:]),
            'matched_means_n_all_resolved': slot_metric(scalar_rows, FOUR, False),
            'matched_means_all_resolved': slot_metric(scalar_rows, FOUR[:2], False),
            'matched_n_all_resolved': slot_metric(scalar_rows, FOUR[2:], False),
            'matched_pair_four_fields': shared.metric(pc['correct'], pc['correct'] + pc['wrong'], pc['unknown'], 'all four numeric fields correct; missing n remains unassessed'),
            'delta_lnRR': shared.metric(sum(r['lnRR_within_0_02'] for r in log_rows), len(log_rows), len(per_pair) - len(log_rows), 'all resolved reference-value bases; four positive compatible means required'),
            'matched_pairs': per_pair, 'scalar_rows': scalar_rows, 'precision_rows': prec_rows,
            'in_scope_reference_ids': sorted(included),
            'cross_scope_matches': [{'reference_id': rid, 'candidate_index': index} for rid, index in score['matches'].items()
                                    if rid in included and index not in candidate_ids]}


def class_counts(rows):
    counts = Counter(r['class'] for r in rows)
    return {c: counts[c] for c in CLASSES}


def csv_overlay(name, rows):
    fields = ['record_id', 'paper_id', 'version', 'class', 'reason', 'outcome_group',
              'treatment_label', 'control_label', 'reference_included', 'source_path']
    with (OUT / name).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def render(result):
    def m(x):
        return shared.show_metric(x) + (f"; U={x['not_assessed']}" if x.get('not_assessed') else '')
    def bounds(x):
        return 'NA' if x['lower'] is None else f"{x['lower']:.2%}..{x['upper']:.2%}"
    def row(label, x):
        return f"| {label} | {x['candidate_count']} | {m(x['recall'])} | {m(x['precision'])}; [{bounds(x['precision'])}] | {x['out_of_scope_candidates']} / {x['unclear_candidates']} | {m(x['matched_means'])} | {m(x['matched_n'])} | {m(x['matched_means_n'])} | {m(x['delta_lnRR'])} |"
    head = ['| Population / scope | In-scope candidates | Recall | Precision; bounds | Out / unclear candidates | Means | n | Means+n | abs(delta lnRR) <= .02 |',
            '|---|---:|---|---|---:|---|---|---|---|']
    lines = ['# RESCOPE1: article comparison scope', '',
             'Offline rescore; provider calls=0; new spend=0. No source artifact, benchmark, pipeline or launcher was edited. source_accuracy_verified=false; analysis_ready=false.', '',
             '## Source and rules', '',
             'Draft: `materials/user_provided/文章信息/0-Draft-Meta-RR.pdf`, physical page 2, sections 2.1 and 2.2; physical page 3, Figure 1 caption. Section 2.1 requires field conditions, target crops and otherwise similar management. Figure 1 defines NT/RT versus CT with RR/CR categories. Section 2.2 uses means and replication counts. The contract defines strict and broad variants; no default n or within-site pooling from the draft is performed.', '',
             'Structured resolved Tier-1 fields take precedence, then inventory metadata, then the reviewed generic label dictionary. Semantic labels link Tier-1 evidence across versions; IDs are used only within their own inventory. Retained surface and incorporated residue both count as residue retained. Mixed/unknown states are not assumed equal; identical explicit marginal factors can establish a shared distribution. Explicit balanced-management comparison evidence can establish equality when individual component states are unreported. Known fertilizer, irrigation, amendment or warming differences remain unclear; no allowed class exists for a tillage contrast with other management changes. Broad requires an explicit RR/CR difference, resolved component states and common-management evidence. A crossed factorial comparison can use explicit equal N, irrigation and weed-management fields in the same experiment as evidence of otherwise similar management. This is a disclosed metadata-based operational inference. Reversed CT-versus-CA rows are unclear and are never numerically inverted. Signed residue tokens require capital R; a lowercase rice-system suffix such as CT-r does not imply residue removal.', '',
             'Scope classification uses saved metadata and evidence, not a fresh PDF audit of 30 studies. Generic codes such as NF or T have no universal inferred meaning. Soil measurements during a target-crop rotation fallow can remain eligible; permanent non-cropped reference arms are excluded. Mixed target/non-target sampled-crop labels remain unclear.', '',
             '## Classification counts', '',
             '| Class | References all 30 | References same 20 | v5.11 all 30 | v5.11 same 20 | v6 same 20 |', '|---|---:|---:|---:|---:|---:|']
    for cls in CLASSES:
        lines.append('| ' + cls + ' | ' + ' | '.join(str(result['class_counts'][p][cls]) for p in ('references_all30', 'references_same20', 'v5_11_all30', 'v5_11_same20', 'v6_same20')) + ' |')
    lines += ['', '## Headline: same 20', ''] + head
    for variant in ('strict', 'broad'):
        for pop in ('v5_11_same20', 'v6_same20'): lines.append(row(pop + ' / ' + variant, result['scores'][pop][variant]))
    lines += ['', '## v5.11 all 30', ''] + head
    for variant in ('strict', 'broad'): lines.append(row('v5_11_all30 / ' + variant, result['scores']['v5_11_all30'][variant]))
    lines += ['', '## Outcome groups', ''] + head
    for pop in ('v5_11_same20', 'v6_same20', 'v5_11_all30'):
        for variant in ('strict', 'broad'):
            for group, x in result['scores'][pop][variant]['outcome_groups'].items(): lines.append(row(pop + ' / ' + variant + ' / ' + group, x))
    lines += ['', '## Metric definitions and expanded value evidence', '',
              'Recall counts captured included references in scope. Unresolved reference claims, excluded references and unclear scope do not enter the recall denominator. Precision is valid/(valid+invalid), with unmatched/ambiguous candidates unknown. Bounds treat unknown candidates as all invalid or all valid and are identification bounds, not confidence intervals. Out-of-scope candidates are information only. U denotes unassessed records or scalar slots.', '',
              'SCORE2 matches the full population before scope/group slicing, retaining competing edges. A scope filter never manufactures a new unique match. A captured reference must have an in-scope candidate. Full match ambiguities and cross-scope matches are saved. Groups slice these same results.', '',
              'Headline accuracy uses only the four mean/n slots and the unchanged SCORE2 dual/spot/rule value bases. Correct numeric slots / (correct+wrong); confirmed both-missing slots are excluded. Sole-checker/unresolved slots remain unknown. Matched-pair accuracy is conditional on each version\'s matched subset. The all-resolved sensitivity and all-four-numeric pair accuracy are below. No SD enters these metrics. The lnRR diagnostic uses every resolved value basis with four positive, unit-compatible means; missing or nonpositive means are unassessed. It is a diagnostic comparison, not project effect estimation.', '',
              '| Population / scope | Four slots, all resolved bases | Means, all resolved | n, all resolved | All four numeric fields correct, pair-level primary |', '|---|---|---|---|---|']
    for pop, variants in result['scores'].items():
        for variant, x in variants.items():
            lines.append(f"| {pop} / {variant} | {m(x['matched_means_n_all_resolved'])} | {m(x['matched_means_all_resolved'])} | {m(x['matched_n_all_resolved'])} | {m(x['matched_pair_four_fields'])} |")
    v6 = result['scores']['v6_same20']['broad']
    lines += ['', f"For v6 broad, the primary mean metric contains {v6['matched_means']['missing_candidate_slots']} missing-candidate mean slots and {v6['matched_means']['numeric_disagreements']} resolved numeric disagreements. The lnRR diagnostic has {v6['delta_lnRR']['denominator']} assessable matched pairs; an NA result is not a zero success rate.", '',
              '| Population / scope | In-scope unresolved reference claims outside recall denominator | Captured reference linked to candidate outside scope |', '|---|---:|---:|']
    for pop, variants in result['scores'].items():
        for variant, x in variants.items():
            lines.append(f"| {pop} / {variant} | {x['in_scope_unresolved_reference_claims']} | {len(x['cross_scope_matches'])} |")
    lines += ['', '## Audit and reproducibility', '',
              'Audit sample: seed 20261130, Python random.Random, sorted IDs, without replacement. Forty references sampled from all 2,057 benchmark rows; twenty candidates sampled from the combined v5.11 all-30 and v6 same-20 populations. Evidence records include labels, inventory/metadata links, Tier-1 resolution quotes and the exact rule reason.', '',
              'Reference audit: `reports/v6_dev30_pilot_20261130/rescope1/audit_references_40.json`.',
              'Candidate audit: `reports/v6_dev30_pilot_20261130/rescope1/audit_candidates_20.json`.',
              'Full overlays: `reference_overlay.json`, `reference_overlay.csv`, `candidate_overlay.json`, `candidate_overlay.csv`; all unclear rows: `unclear.json`; scores: `scores.json`; full-graph matches: `alignment.json`; input SHA256 manifest: `input_integrity.json`; dictionary: `label_dictionary.json`; extracted draft sections: `article_scope_source.txt` (all in the same rescope1 directory).', '',
              '## Tests', '', result.get('tests', 'See test_results.txt for actual unittest output.'), '',
              'Command: `python -B -m unittest extraction_v6.test_rescope_article extraction_v6.test_score2 -v`.', '',
              '## Problems and limits', '']
    lines.extend(result['problems'])
    lines += ['', 'Input integrity: ' + result.get('input_integrity', 'pending') + '.', '']
    (OUT / 'RESCOPE_REPORT.md').write_text('\n'.join(lines), encoding='utf-8')


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    map_path = shared.STEP2 / 'final_pipeline_map.json'
    mapping = read(map_path)
    completed = set(read(shared.RUN / 'run_result.json')['completed'])
    all_ids = {r['paper_id'] for r in mapping['papers']}
    if len(all_ids) != 30 or len(completed) != 20 or not completed <= all_ids:
        raise ValueError('Frozen 30/20 population mismatch')
    inventories, sources, populations = {}, {}, {'v5_11_all30': [], 'v6_same20': []}
    for row in sorted(mapping['papers'], key=lambda r: r['paper_id']):
        pid = row['paper_id']
        folder = Path(row['final_run_folder']) / 'papers' / pid
        p = folder / 'pairs.json'
        if p.resolve() != Path(row['pairs']['path']).resolve() or digest(p) != row['pairs']['sha256']:
            raise ValueError('Step 2 frozen pair integrity mismatch: ' + pid)
        pairs = read(p)
        inventories['v5_11', pid] = read(folder / 'inventory.json')
        populations['v5_11_all30'].extend(pairs)
        for pair in pairs: sources['v5_11', pair['pair_id']] = str(p)
    pair_folders = sorted(p.parent for p in (shared.RUN / 'papers').glob('*/pairs.json'))
    if {p.name for p in pair_folders} != completed:
        raise ValueError('Pilot pairs folders disagree with completed-20 population')
    for folder in pair_folders:
        pairs = read(folder / 'pairs.json')
        inventories['v6', folder.name] = read(folder / 'frozen_inventory.json')['inventory']
        populations['v6_same20'].extend(pairs)
        for pair in pairs: sources['v6', pair['pair_id']] = str(folder / 'pairs.json')
    populations['v5_11_same20'] = [p for p in populations['v5_11_all30'] if p['paper_id'] in completed]
    for filename in ('verified_pairs.csv', 'verification_log.csv'):
        p = shared.BENCHMARK / filename
        INPUTS[str(p.resolve())] = digest(p)
    INPUTS[str(Path(shared.__file__).resolve())] = digest(shared.__file__)
    refs, logs = shared.load_benchmark()
    catalog = Catalog(inventories, logs)
    ref_overlay = []
    for r in refs:
        decision = classify(dict(r['comparison'], paper_id=r['paper_id']), catalog)
        ref_overlay.append(dict(decision, record_id=r['id'], paper_id=r['paper_id'], version='reference',
                                reference_included=r['included'], source_path=str(shared.BENCHMARK / 'verified_pairs.csv')))
    ro = {r['record_id']: r for r in ref_overlay}
    candidates, byversion = [], {}
    for version, pop in [('v5_11', 'v5_11_all30'), ('v6', 'v6_same20')]:
        byversion[version] = {}
        for p in populations[pop]:
            row = dict(classify(p, catalog, version), record_id=p['pair_id'], paper_id=p['paper_id'],
                       version=version, source_path=sources[version, p['pair_id']])
            candidates.append(row)
            if p['pair_id'] in byversion[version]: raise ValueError('Duplicate candidate ID within version')
            byversion[version][p['pair_id']] = row
    invalid = [{'id': r['item_id'], 'paper_id': r['paper_id'], 'comparison': r['values']}
               for r in logs if r.get('kind') == 'pair' and (r.get('resolution') or {}).get('status') == 'spurious']
    io = {r['id']: classify(dict(r['comparison'], paper_id=r['paper_id']), catalog) for r in invalid}
    save('reference_overlay.json', ref_overlay)
    save('candidate_overlay.json', candidates)
    save('invalid_reference_overlay.json', io)
    csv_overlay('reference_overlay.csv', ref_overlay)
    csv_overlay('candidate_overlay.csv', candidates)
    save('unclear.json', [r for r in ref_overlay + candidates if r['class'] == 'unclear'])
    save('label_dictionary.json', {'patterns': LABEL_DICTIONARY, 'residue_retention_equivalence': ['retained_surface', 'incorporated'],
                                  'crop_aliases': CROP_ALIASES, 'residue_signed_tokens_case_sensitive': True,
                                  'review_basis': 'generic terms reviewed against observed labels and structured metadata; no paper-specific code mapping'})
    rng = random.Random(20261130)
    save('audit_references_40.json', {'seed': 20261130, 'population': len(ref_overlay),
         'rows': rng.sample(sorted(ref_overlay, key=lambda r: r['record_id']), 40)})
    save('audit_candidates_20.json', {'seed': 20261130, 'population': len(candidates),
         'rows': rng.sample(sorted(candidates, key=lambda r: (r['version'], r['record_id'])), 20)})
    import fitz
    pdfs = list((ROOT / 'materials/user_provided').glob('*/0-Draft-Meta-RR.pdf'))
    if len(pdfs) != 1: raise ValueError('Draft article is not unique')
    INPUTS[str(pdfs[0].resolve())] = digest(pdfs[0])
    with fitz.open(pdfs[0]) as doc:
        excerpt = '\n\n'.join(f'PHYSICAL PAGE {i+1}\n{doc[i].get_text()}' for i in (1, 2))
    (OUT / 'article_scope_source.txt').write_text(excerpt, encoding='utf-8')
    result = {'provider_calls': 0, 'new_spend_usd': 0, 'source_accuracy_verified': False, 'analysis_ready': False,
              'matcher': shared.MATCHER_VERSION, 'matcher_sha256': digest(shared.__file__),
              'classifier_sha256': digest(__file__), 'completed_paper_ids': sorted(completed), 'all_paper_ids': sorted(all_ids),
              'class_counts': {'references_all30': class_counts(ref_overlay),
                              'references_same20': class_counts([r for r in ref_overlay if r['paper_id'] in completed])},
              'scores': {}, 'problems': [
                  'Frozen references and resolved Tier-1 metadata are largely model-based; this is not source accuracy verification.',
                  'Unresolved residue/rotation/comparability and non-RR/CR cointerventions leave scope unclear and excluded from every denominator.',
                  'The eight-class contract has no out_other_management or reversed-direction class; these cases are explicitly listed as unclear.',
                  'The v6 pilot completed 20/30; same-20 results describe completers and do not measure all-paper pipeline success.',
                  'Sparse dual/spot/rule scalar evidence limits headline accuracy; all-resolved sensitivity includes weaker single-checker evidence.',
                  'Matched-pair means/n accuracy is conditional on differing matched subsets; lnRR diagnostics require positive resolved compatible means.',
                  'Full-graph ambiguity is retained; classification alone does not validate unmatched candidate pairs.'
              ]}
    alignment = {}
    for pop, pairs in populations.items():
        pids = all_ids if pop.endswith('all30') else completed
        version = 'v6' if pop.startswith('v6') else 'v5_11'
        co = byversion[version]
        rr = [r for r in refs if r['paper_id'] in pids]
        score = shared.score_pairs(pairs, rr, [r for r in invalid if r['paper_id'] in pids])
        result['class_counts'][pop] = class_counts([co[p['pair_id']] for p in pairs])
        result['scores'][pop] = {}
        for variant in ('strict', 'broad'):
            scoped = summarize(score, pairs, rr, ro, co, io, variant)
            scoped['outcome_groups'] = {g: summarize(score, pairs, rr, ro, co, io, variant, g)
                                        for g in ('grain_yield', 'bulk_SOC', 'others')}
            result['scores'][pop][variant] = scoped
        alignment[pop] = {k: score[k] for k in ('matches', 'match_details', 'alignment_ambiguities', 'field_defects')}
        alignment[pop]['candidate_order'] = [{'paper_id': p['paper_id'], 'pair_id': p['pair_id']} for p in pairs]
    integrity = [{'path': p, 'before_sha256': h, 'after_sha256': digest(p), 'unchanged': h == digest(p)} for p, h in sorted(INPUTS.items())]
    if not all(r['unchanged'] for r in integrity): raise ValueError('Read-only input changed during scoring')
    result['input_integrity'] = f"PASS: {len(integrity)} read-only input files unchanged; all 30 v5.11 pair hashes match frozen map"
    test_path = OUT / 'test_results.txt'
    if test_path.exists():
        test_text = test_path.read_text(encoding='utf-8-sig')
        match = re.search(r'Ran (\d+) tests? in ([\d.]+)s', test_text)
        if match and re.search(r'^OK\s*$', test_text, re.M):
            result['tests'] = f"PASS: {match[1]} tests, {match[2]} seconds. Actual output: rescope1/test_results.txt."
    save('input_integrity.json', integrity)
    save('alignment.json', alignment)
    save('scores.json', result)
    render(result)
    print(json.dumps({'report': str(OUT / 'RESCOPE_REPORT.md'), 'class_counts': result['class_counts']}))


if __name__ == '__main__':
    main()
