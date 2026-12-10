"""Conservative, source-preserving CHK2 comparison normalization. Offline only."""
import copy
import csv
import re
from collections import Counter
from step2_common import CODE, digest, normalized, require

VERSION = 'chk2-codebook-granularity-v1'
DIMENSIONS = ('outcome', 'treatment_label', 'control_label', 'year_or_season',
              'depth', 'aggregation_basis', 'measurement_basis', 'experiment', 'site', 'crop')


def canon(value):
    text = normalized('' if value is None else str(value))
    return re.sub(r'\s+', ' ', text.replace('–', '-').replace('—', '-')).strip()


def normalized_key(row):
    return digest({k: canon(row.get(k)) for k in DIMENSIONS})[:24]


def outcome_scope(row):
    """Manual section 4 is the active scope, ontology is the vocabulary, not activation."""
    name = canon(row['outcome'])
    details = name + ' ' + canon(row.get('measurement_basis'))
    if 'bulk density' in name:
        return 'excluded', 'SP01', 'Supporting bulk density, not a target comparison'
    if re.search(r'ecosystem|\bnee\b|\breco\b', name):
        return 'excluded', None, 'Ecosystem exchange/respiration or flux-slope WUE is not the section 4 target'
    if re.search(r'\bc[34][- ]|isotope|ca-bound|fe/al-bound', name):
        return 'requires_verification', None, 'Source-attributed or chemically bound pool needs scope/definition review'
    if re.search(r'fraction|associated|aggregate|\bpom\b|labile', name):
        return 'requires_verification', 'SC04/SC05/SC06 or SC01/SC02 carbon_pool', 'Ontology-listed SOC pool versus active manual scope requires an explicit determination; never substitute bulk SOC'
    if re.search(r'microbial biomass c|microbial biomass carbon|\bmbc\b', name):
        return ('requires_verification' if 'stock' in name else 'in_scope'), 'SB01', 'MBC; retain stock/concentration distinction'
    if 'grain yield' in name or name == 'yield':
        return 'in_scope', 'FP01', 'Grain yield with printed area/moisture basis retained'
    if re.search(r'\bsoc\b|soil c stock|soil organic matter', name):
        code = 'SC03' if re.search(r'rate|sequestration', name) else 'SC02' if 'stock' in name else 'SC01'
        if 'organic matter' in name:
            return 'requires_verification', 'SC09', 'SOM is distinct from SOC; section 4 activation/definition needs review'
        return 'in_scope', code, 'SOC: concentration, stock, change and rate remain distinct'
    if re.search(r'\bco2\b|co2-c', name):
        return ('requires_verification' if re.search(r'per t c applied|/t c applied|input.normalized', details) else 'in_scope'), 'GH03', 'Soil CO2 rate and cumulative emission remain distinct'
    if re.search(r'\bwue\b|water use efficiency|\bswue\b|\bpue\b|precipitation use efficiency', name):
        return ('requires_verification' if re.search(r'\bswue\b|\bpue\b', name) else 'in_scope'), 'WT06', 'WUE denominator and formula must be checked'
    if 'depletion' in name or 'wfps' in name:
        return 'requires_verification', 'WT01/WT02', 'Derived water measure requires target-definition review'
    if re.search(r'soil.*water|water.*planting|soil.*moisture', name):
        return 'in_scope', 'WT02' if re.search(r'storage|profile|planting.*mm', details) else 'WT01', 'Water content/storage remain distinct'
    if 'runoff' in name:
        return 'in_scope', 'proposed_runoff', 'Manual section 4 permits proposed runoff codes; retain depth/coefficient'
    if re.search(r'\bnue\b|nitrogen use efficiency', name):
        return 'in_scope', 'NT06', 'Check required NUE formula'
    if 'total cost' in name:
        return 'in_scope', 'EC04', 'Total cost only'
    return 'requires_verification', None, 'No deterministic active-target mapping; checker must decide from section 4'


def season(value):
    text = canon(value)
    if not text:
        return None, ['year_or_season_unreported']
    # An explicit day/month with one year is a sampling date, not a new season.
    years = list(dict.fromkeys(re.findall(r'\b(?:19|20)\d{2}\b', text)))
    if len(years) == 1 and re.search(r'jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec', text):
        if not re.search(r'season|rains|baseline|fallow|main growing', text):
            return years[0], []
    if re.fullmatch(r'(?:19|20)\d{2}-\d{2}-\d{2}', text):
        return text[:4], []
    if len(years) == 1 and re.fullmatch(r'\d{4}\s*\([^)]*\)', text):
        # Do not remove an explicitly named season or crop phase.
        if not re.search(r'season|rains|phase|baseline|fallow', text):
            return years[0], []
    return text, []


def outcome_identity(row, code):
    name = canon(row['outcome'])
    # Strip unit/method prose only for unambiguous bulk target names.
    if code == 'FP01':
        return 'grain_yield'
    if code == 'SB01':
        return 'microbial_biomass_c_stock' if 'stock' in name else 'microbial_biomass_c'
    if code in ('SC01', 'SC02', 'SC03'):
        return ('soc_stock_change' if 'change' in name else 'soc_sequestration_rate' if code == 'SC03'
                else 'soc_stock' if code == 'SC02' else 'soc_volumetric_concentration' if 'volumetric' in name else 'soc_concentration')
    if code == 'GH03':
        return 'co2_cumulative' if 'cumulative' in name else 'co2_flux_rate'
    if code in ('WT01', 'WT02'):
        return 'soil_water_storage' if code == 'WT02' else 'soil_water_content'
    return name


def measurement(row, outcome):
    text = canon(row.get('measurement_basis')) + ' ' + canon(row['outcome'])
    tags = []
    for token, pattern in (
        ('change', r'change|baseline-relative'), ('rate', r'accumulation rate|sequestration|annual rate'),
        ('esm', r'equivalent soil mass|\besm\b'), ('fixed_depth', r'fixed.depth'),
        ('gravimetric', r'gravimetric'), ('volumetric', r'volumetric|m3/m3|m3 m-3|cm3 cm-3'),
        ('planted_area', r'planted area|sown.area'), ('gross_area', r'gross|whole.plot area'),
        ('background', r'site background|recalculated from'),
        ('per_c_applied', r'per t c applied|/t c applied|input.normalized'),
        ('mass_per_volume', r'kg(?: c)?\s*(?:/m3|m-3)')):
        if re.search(pattern, text):
            tags.append(token)
    # These are labelled marginal summaries, not duplicate annual cells.
    if re.search(r'annualized|rotation.level|rotation mean', text):
        tags.append('rotation_aggregate')
    if 'wue' in outcome or 'efficiency' in outcome:
        tags.append(canon(row['outcome']))  # Do not infer denominator equivalence.
    # A fraction can be named only in the basis column. Never collapse distinct
    # particle-size pools merely because the outcome and treatment labels match.
    if re.search(r'fraction|associated|aggregate|labile|bound', text):
        sizes = re.findall(r'(?:[<>]=?\s*)?\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?\s*(?:um|µm|μm)\b', text)
        tags.extend('pool_size:' + re.sub(r'\s+', '', s) for s in sizes)
        if 'bulk soil' in text:
            tags.append('pool:bulk_soil')
    if not tags:
        tags.append('reported_basis')
    return '|'.join(tags)


def normalize_expected(answer):
    groups, excluded = {}, []
    rows = answer['expected_comparisons']
    for index, raw in enumerate(rows, 1):
        status, code, reason = outcome_scope(raw)
        if status == 'excluded':
            excluded.append(dict(source_index=index, reason=reason, outcome=raw['outcome']))
            continue
        row = copy.deepcopy(raw)
        year, pending = season(row.get('year_or_season'))
        labels = ' '.join(canon(row.get(f)) for f in ('treatment_label', 'control_label', 'measurement_basis'))
        aggregation = 'labelled_marginal' if re.search(r'marginal|main.effect|averaged over|pooled over|combined over|annualized|rotation.level', labels) else 'cell'
        outcome = outcome_identity(row, code)
        row.update(outcome=outcome, year_or_season=year, aggregation_basis=aggregation,
                   measurement_basis=measurement(raw, outcome), timepoint=None,
                   scope_status=status, ontology_id=code, scope_reason=reason)
        # Unknown measurement definitions and scope are deliberately deferred.
        if status == 'requires_verification':
            pending.append('scope_or_definition')
        if re.search(r'unresolved|unknown|ordinal|placeholder|exact.*not|gaps', canon(raw.get('timepoint')) + ' ' + canon(raw.get('measurement_basis'))):
            pending.append('source_dimensions_or_overlap')
        if aggregation == 'labelled_marginal':
            pending.append('confirm_labelled_marginal_basis')
        key = normalized_key(row)
        source = dict(source_index=index, original=raw)
        if key not in groups:
            row.update(expected_key=key, source_entries=[], normalization_pending=[], collapsed_count=0)
            groups[key] = row
        g = groups[key]
        g['source_entries'].append(source)
        g['normalization_pending'] = sorted(set(g['normalization_pending'] + pending))
        g['collapsed_count'] = len(g['source_entries']) - 1
    result = list(groups.values())
    return dict(version=VERSION, raw_count=len(rows), expected_comparisons=result,
        normalized_count=len(result), collapsed_count=sum(r['collapsed_count'] for r in result),
        excluded_count=len(excluded), excluded=excluded,
        requires_verification_count=sum(bool(r['normalization_pending']) for r in result),
        scope_counts=dict(Counter(r['scope_status'] for r in result)),
        count_status='provisional_until_checker_confirms_scope_dimensions_and_overlaps',
        collapse_rule='Ignore source location and within-season sampling date; retain outcome definition, arm pair, year/season, depth, cell or labelled marginal, experiment/site/crop and measurement basis')


def effective_expected(packet, answer):
    return answer.get('final_expected_comparisons', []) if packet.get('granularity_version') == VERSION else packet['expected_comparisons']


def complete_checkers(packets, answers):
    """A checker supplies recall only when both enumeration phases are complete."""
    return tuple(c for c in ('gpt', 'gemini')
        if packets[c]['own_prescan']['enumeration_complete']['value'] is True
        and answers[c].get('enumeration_complete', {}).get('value') is True)


def recall_mode(packets, answers):
    count = len(complete_checkers(packets, answers))
    return ('not_assessed', 'single_checker_enumeration', 'dual_checker_enumeration')[count]
