"""Fully required, closed JSON objects for the Responses strict-schema format."""
import copy
import math
import jsonschema

def obj(**properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}

def arr(items):
    return {'type': 'array', 'items': items}

def enum(*values):
    return {'type': 'string', 'enum': list(values)}

S = {'type': 'string'}
NS = {'type': ['string', 'null']}
N = {'type': ['number', 'null']}
I = {'type': 'integer'}
B = {'type': 'boolean'}
STRINGS = arr(S)
ERROR = enum('SD', 'SE', 'CI95', 'LSD', 'range', 'none_shown', 'unclear', 'not_applicable')
PANEL_INVENTORY = obj(
    panel_label=S, chart_type=enum('bar', 'line', 'scatter', 'box', 'stacked_bar', 'area', 'map', 'photo',
                                  'diagram', 'flowchart', 'table_as_image', 'other'),
    outcome_variable_as_printed=S, y_unit_as_printed=NS, y_scale=enum('linear', 'log', 'other', 'not_applicable'),
    x_variable_as_printed=S, x_unit_as_printed=NS, legend_entries_as_printed=STRINGS,
    years=STRINGS, depths=STRINGS, timepoints_or_dates=STRINGS, crops=STRINGS, sites=STRINGS,
    error_bar_type=ERROR, error_basis_quote=NS, n_as_stated=NS,
    significance_letters_present=B, numeric_extractable=B, nonnumeric_description=NS,
    dense=B, estimated_data_points=I,
)
REGION = obj(page=I, bbox_normalized={'anyOf': [
    {'type': 'array', 'items': {'type': 'number'}}, {'type': 'null'}]})
FIGURE = obj(figure_key=S, figure_label_as_printed=S, pages=arr(I), caption_as_seen=S,
             page_regions=arr(REGION), panels=arr(PANEL_INVENTORY))
INVENTORY = obj(figures=arr(FIGURE), no_figures=B, figure_mentions_not_found_in_pdf=STRINGS,
                pages_reviewed=arr(I), notes=STRINGS)
POINT = obj(x_category_or_value_as_printed=S, year=NS, depth=NS, timepoint=NS, crop=NS, site=NS,
            y_value=N, y_value_method=enum('printed_label', 'graph_read_approximation', 'not_readable'),
            error_value=N, error_type=ERROR, error_reading_method=NS, significance_letters=NS,
            n_as_stated=NS, confidence=enum('high', 'medium', 'low'), note=NS)
PANEL_EXTRACTION = obj(panel_label=S, outcome_variable_as_printed=S, y_unit_as_printed=NS,
                       x_unit_as_printed=NS,
                       axis_calibration=obj(x_ticks_as_printed=STRINGS, y_ticks_as_printed=STRINGS,
                                            y_scale=enum('linear', 'log', 'other', 'not_applicable'), notes=NS),
                       series=arr(obj(legend_label_as_printed=S, treatment_note=NS, points=arr(POINT))),
                       unreadable_items=STRINGS, panel_notes=STRINGS)
EXTRACTION = obj(figure_key=S, panels=arr(PANEL_EXTRACTION), figure_notes=STRINGS)

# Coordinate content is normalized locally; the API still requests numeric items.
LOCAL_INVENTORY = copy.deepcopy(INVENTORY)
LOCAL_INVENTORY['properties']['figures']['items']['properties']['page_regions']['items']['properties']['bbox_normalized']['anyOf'][0]['items'] = {}
FROZEN_INVENTORY = copy.deepcopy(LOCAL_INVENTORY)
FROZEN_INVENTORY['properties']['figures']['items']['properties']['status'] = enum('not_located_in_pdf')

def validate(data, schema):
    if schema is INVENTORY:
        schema = LOCAL_INVENTORY
    jsonschema.Draft202012Validator(schema).validate(data)

def valid_bbox(bbox):
    return (isinstance(bbox, list) and len(bbox) == 4
            and all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in bbox)
            and bbox[0] < bbox[2] and bbox[1] < bbox[3])

def unique_label(label, seen):
    result, suffix = label, 2
    while result in seen:
        result = f'{label}_dup{suffix}'
        suffix += 1
    seen.add(result)
    return result

def validate_inventory(data, page_count, *, frozen=False):
    """Return a normalized copy and flags; bookkeeping never invalidates a paper."""
    validate(data, FROZEN_INVENTORY if frozen else INVENTORY)
    data, flags = copy.deepcopy(data), []
    def flag(name, **details):
        flags.append({'flag': name, **details})
    if sorted(data['pages_reviewed']) != list(range(1, page_count + 1)):
        flag('pages_reviewed_incomplete', missing_pages=sorted(set(range(1, page_count + 1)) - set(data['pages_reviewed'])),
             pages_reviewed=data['pages_reviewed'])
    if data['no_figures'] != (not data['figures']):
        flag('no_figures_normalized', old_value=data['no_figures'], new_value=not data['figures'])
        data['no_figures'] = not data['figures']
    seen = set()
    for index, f in enumerate(data['figures'], 1):
        original_key = f['figure_key']
        f['figure_key'] = unique_label(original_key if original_key.strip() else f'FIG_UNKEYED_{index}', seen)
        key = f['figure_key']
        if key != original_key:
            flag('figure_key_normalized', figure_index=index, old_value=original_key, new_value=key)
        pages = []
        for page in f['pages']:
            if not 1 <= page <= page_count:
                flag('figure_page_out_of_range', figure_key=key, page=page)
            elif page in pages:
                flag('duplicate_figure_page', figure_key=key, page=page)
            else:
                pages.append(page)
        regions = {}
        for region in f['page_regions']:
            page = region['page']
            if not 1 <= page <= page_count:
                flag('region_page_out_of_range', figure_key=key, page=page)
                continue
            if page not in pages:
                pages.append(page)
                flag('region_page_added', figure_key=key, page=page)
            if page in regions:
                flag('duplicate_page_region', figure_key=key, page=page)
                continue
            bbox = region['bbox_normalized']
            if not valid_bbox(bbox):
                flag('crop_fallback_full_page', figure_key=key, page=page,
                     reason='missing_bbox' if bbox is None else 'invalid_bbox')
                region['bbox_normalized'] = None
            regions[page] = region
        for page in pages:
            if page not in regions:
                regions[page] = {'page': page, 'bbox_normalized': None}
                flag('page_region_missing', figure_key=key, page=page)
                flag('crop_fallback_full_page', figure_key=key, page=page, reason='missing_region')
        f['pages'], f['page_regions'] = pages, [regions[p] for p in pages]
        if not pages:
            f['status'] = 'not_located_in_pdf'
            flag('not_located_in_pdf', figure_key=key)
        if not f['panels']:
            f['panels'] = [{
                'panel_label': 'unlabeled', 'chart_type': 'other', 'outcome_variable_as_printed': '',
                'y_unit_as_printed': None, 'y_scale': 'not_applicable', 'x_variable_as_printed': '',
                'x_unit_as_printed': None, 'legend_entries_as_printed': [], 'years': [], 'depths': [],
                'timepoints_or_dates': [], 'crops': [], 'sites': [], 'error_bar_type': 'not_applicable',
                'error_basis_quote': None, 'n_as_stated': None, 'significance_letters_present': False,
                'numeric_extractable': False, 'nonnumeric_description': 'No panel inventory supplied',
                'dense': False, 'estimated_data_points': 0}]
            flag('no_panel_inventory', figure_key=key)
        labels = set()
        for panel in f['panels']:
            old_label = panel['panel_label']
            panel['panel_label'] = unique_label(old_label, labels)
            if panel['panel_label'] != old_label:
                flag('panel_label_normalized', figure_key=key, old_value=old_label, new_value=panel['panel_label'])
            if panel['estimated_data_points'] < 0:
                flag('estimated_data_points_clamped', figure_key=key, panel_label=panel['panel_label'],
                     old_value=panel['estimated_data_points'], new_value=0)
                panel['estimated_data_points'] = 0
    return data, flags

def valid_extraction_panels(data, figure, wanted):
    """Recover valid complete panels when other panels or the top-level shape fail."""
    found = {}
    if not isinstance(data, dict) or data.get('figure_key') != figure['figure_key']:
        return found
    panels = data.get('panels')
    if not isinstance(panels, list):
        return found
    labels = [p.get('panel_label') for p in panels if isinstance(p, dict)]
    for p in panels:
        if not isinstance(p, dict):
            continue
        label = p.get('panel_label')
        if label not in wanted or labels.count(label) != 1:
            continue
        try:
            validate(p, PANEL_EXTRACTION)
            p = copy.deepcopy(p)
            for s in p['series']:
                for point in s['points']:
                    if point['y_value'] is None and point['y_value_method'] != 'not_readable':
                        point['y_value_method'] = 'not_readable'
                        point['normalization_flags'] = ['method_normalized_to_not_readable']
                    if point['y_value'] is not None and point['y_value_method'] == 'not_readable':
                        point['y_value'] = None
                        point['normalization_flags'] = ['value_dropped_contradictory_not_readable']
            found[label] = p
        except (jsonschema.ValidationError, ValueError):
            continue
    return found
