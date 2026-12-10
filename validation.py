"""Non-mutating, evidence-scoped table validation. Never auto-retry capability gaps."""
from collections import Counter
import hashlib,re
import numpy as np
from PIL import Image
from bs4 import BeautifulSoup
from geometry import infer,collect_glyphs,make_rows
from audit import check,parse,canonical
from output_checks import output_checks

VERSION='1.9.0-dev'

def raster_structure(image):
    """Describe visible rulings / text bands without claiming text recognition."""
    a=np.asarray(image.convert('L'))
    ink=a<150
    # Horizontal ruling evidence only; content/cell values are not inferred.
    y=np.flatnonzero(ink.mean(axis=1)>.60)
    lines=[]
    for v in y:
        if lines and v-lines[-1][-1]<=2:lines[-1].append(int(v))
        else:lines.append([int(v)])
    return {'width':image.width,'height':image.height,
            'horizontal_rulings_y':[round(sum(g)/len(g),2) for g in lines],
            'pixel_content_present':bool(ink.mean()>.001),
            'text_accuracy_verified':False,'evidence_role':'layout_only'}

def numeric_inventory(text):
    from numeric_tokens import numeric_inventory as inventory
    return inventory(text)

def validate(raw,page,bbox,clockwise=0,image=None,geometry=None):
    g=geometry if geometry is not None else infer(page,bbox,clockwise)
    d=check(raw,g)
    reasons=set(g.get('reasons',[]));headers=g.get('header_review_reasons',[])
    from panels import split_panels
    try:
        panels=split_panels(raw)
        p=parse(panels[0]) if len(panels)==1 else None
        malformed=False
    except Exception:
        panels=[];p=None;malformed=True
    out={'version':VERSION,'geometry':g,'legacy_diagnostics':d,
         'source_accuracy_verified':False,'analysis_ready':False,
         'capability_limits':[],'suspected_content_conflicts':[],
         'automatically_confirmed_ocr_errors':[], 'automatic_gpu_retry':False}
    if not g.get('glyph_count',0):
        out['validation_route']='pixel_review_required'
        out['capability_limits'].append('no_visible_native_text')
    elif g.get('invalid_glyph_count',0):
        out['validation_route']='pixel_review_with_untrusted_encoding'
        out['capability_limits'].append('source_character_map_untrusted')
    elif g.get('geometry_reliable'):
        out['validation_route']='native_full_grid_crosscheck'
    elif g.get('body_geometry_reliable'):
        out['validation_route']='native_body_and_separate_header_review'
    else:
        out['validation_route']='native_coverage_and_pixel_layout_review'
    if headers:out['capability_limits']+=headers
    if not g.get('geometry_reliable'):
        out['capability_limits'].append('row_column_binding_not_verified_even_if_numeric_inventory_matches')
    if reasons:out['capability_limits']+=sorted(reasons)
    out['panel_count']=len(panels)
    out['panel_shapes']=[{k:parse(s)[k] for k in ['rows','columns']} for s in panels]
    if malformed:out['suspected_content_conflicts'].append({'kind':'malformed_ocr_table','detail':d.get('parse_error')})
    elif len(panels)>1:
        out['validation_route']='multiple_panels_require_separate_binding'
        out['capability_limits'].append('panel_to_source_geometry_not_bound')
        out['legacy_diagnostics']={'issues':['multiple_panels_require_separate_binding'],'positional_binding':False,'differences':[]}
    if g.get('glyph_count',0)>=20 and not g.get('invalid_glyph_count',0):
        chars,_,_,_=collect_glyphs(page,bbox,clockwise)
        rows,_=make_rows(chars)
        source=' '.join(' '.join(t['text'] for t in row['tokens']) for row in rows)
        a,b=numeric_inventory(source),numeric_inventory(raw)
        missing=dict(a-b);extra=dict(b-a)
        out['native_numeric_coverage']={'source_count':sum(a.values()),'ocr_count':sum(b.values()),
            'missing_occurrences':missing,'extra_occurrences':extra,
            'scope':'whole crop; captions, units and wrapped runs may differ; visual adjudication required',
            'positional_accuracy_verified':False}
        if missing or extra:out['suspected_content_conflicts'].append({'kind':'numeric_coverage_difference','missing':missing,'extra':extra})
    if image is not None:out['raster_structure']=raster_structure(image)
    # Geometry mismatch itself is NEVER asserted to be an OCR error.
    if d.get('differences'):out['suspected_content_conflicts'].append({'kind':'native_cell_conflicts','items':d['differences']})
    out['output_shape_alerts']=output_checks(raw)
    from semantic_roles import role_review
    out['semantic_role_review']=role_review(raw)
    if out['semantic_role_review']['alerts']:
        out['capability_limits'].append('parent_header_statistical_marker_or_wrapped_row_scope_requires_review')
    from scope_validation import scope_alerts
    out['numeric_merge_scope_alerts']=scope_alerts(raw)
    if out['numeric_merge_scope_alerts']:
        out['capability_limits'].append('numeric_merged_cell_scope_requires_source_review')
    from number_comparison import source_literal_alerts
    out['literal_interpretation_alerts']=source_literal_alerts(raw)
    if out['literal_interpretation_alerts']:
        out['capability_limits'].append('literal_leading_zero_value_not_ready_for_numeric_conversion')
    if out['output_shape_alerts']:
        out['suspected_content_conflicts'].append({'kind':'output_shape_anomalies','items':out['output_shape_alerts']})
    out['review_required']=True
    return out

def retry_decision(diagnostics,adjudication,*,source_sha256,ocr_sha256):
    """Only an explicit, hash-bound pixel finding can authorize a GPU retry."""
    if not adjudication:return {'retry':False,'reason':'no_pixel_confirmed_error'}
    if not source_sha256 or not ocr_sha256:return {'retry':False,'reason':'missing_source_or_ocr_identity'}
    if (adjudication.get('source_sha256')!=source_sha256 or
        adjudication.get('ocr_sha256')!=ocr_sha256):
        return {'retry':False,'reason':'stale_or_unbound_review'}
    if adjudication.get('classification')!='confirmed_ocr_error':
        return {'retry':False,'reason':'capability_limit_or_no_confirmed_error'}
    if not adjudication.get('findings'):
        return {'retry':False,'reason':'no_documented_source_difference'}
    if adjudication.get('resolution')!='targeted_ocr_retry':
        return {'retry':False,'reason':'existing_evidence_or_local_repair_sufficient'}
    return {'retry':True,'reason':'pixel_confirmed_difference_requires_recognition',
            'max_attempts':1,'source_accuracy_verified':False}
