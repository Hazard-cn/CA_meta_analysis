"""One general CPU postprocessing path shared by the cloud worker and replays."""
import hashlib
from audit import typography_guard,check
from structure import repair_structure
from validation import validate,retry_decision
from panels import split_panels
from native_recovery import recover_native_cells
from multiline_values import reconstruct,repair_from_source
from panel_header_recovery import repair_panel_headers
from panel_tail_recovery import repair_panel_tail
from header_partitions import repair_repeated_headers

def process_region(raw,page,bbox,rotation=0,image=None,source_sha256=None,adjudication=None):
    original_hash=hashlib.sha256(raw.encode()).hexdigest()
    before=validate(raw,page,bbox,rotation,image=image)
    g=before['geometry'];corrected=raw;changes=[]
    try:parts=split_panels(raw)
    except ValueError:parts=[]
    # Invalid source encoding and unbound panels cannot authorize an edit.
    if len(parts)==1 and g.get('geometry_reliable') and not g.get('invalid_glyph_count'):
        corrected,changes=repair_structure(raw,g)
        corrected,more=typography_guard(corrected,g);changes+=more
    recovered,more,recovery=recover_native_cells(corrected,g)
    corrected=recovered;changes+=more
    multiline=reconstruct(page,bbox,rotation)
    corrected,more,multiline_binding=repair_from_source(corrected,multiline)
    changes+=more
    multiline['binding']=multiline_binding
    corrected,more,panel_headers=repair_panel_headers(corrected,page,bbox,rotation)
    changes+=more
    corrected,more,panel_tail=repair_panel_tail(corrected,page,bbox,rotation)
    changes+=more
    corrected,more,repeated_headers=repair_repeated_headers(corrected,page,bbox,rotation)
    changes+=more
    final=validate(corrected,page,bbox,rotation,image=image,geometry=g)
    final['native_recovery']=recovery
    if recovery['applied']:
        final['capability_limits'].append('source_bound_candidate_requires_visual_review')
    if multiline_binding['applied']:
        final['capability_limits'].append('multiline_source_reconstruction_requires_visual_review')
    if panel_headers['applied']:
        final['capability_limits'].append('interior_panel_header_rebinding_requires_visual_review')
    if panel_tail['applied']:
        final['capability_limits'].append('recovered_df_footer_suffix_requires_visual_review')
    if repeated_headers['applied']:
        final['capability_limits'].append('repeated_child_parent_partition_requires_visual_review')
    for change in changes:
        change.update(source_sha256=source_sha256,original_ocr_sha256=original_hash,
                      pdf_page=page.number+1,source_bbox_points=list(bbox))
    retry=retry_decision(final,adjudication,source_sha256=source_sha256,ocr_sha256=original_hash)
    return {'candidate':corrected,'changes':changes,'baseline_validation':before,'native_recovery':recovery,'multiline_recovery':multiline,'panel_header_recovery':panel_headers,'panel_tail_recovery':panel_tail,'repeated_header_recovery':repeated_headers,
            'validation':final,'retry_decision':retry,'original_ocr_sha256':original_hash,
            'source_accuracy_verified':False,'analysis_ready':False}
