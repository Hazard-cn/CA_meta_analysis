"""Install a semantic plan into a fresh, empty initial-extraction workspace."""
from pathlib import Path
from datetime import datetime,timezone
import json,shutil,time,csv
from compile_semantics import materialize,CORE
from validate_extraction import validate_paper
from evidence_contract import RELEASE_VERSION

def finalize(paper):
    paper=Path(paper).resolve();started=time.monotonic()
    manifest=json.loads((paper/'change_log_manifest.json').read_text(encoding='utf-8-sig'))
    if manifest.get('mode')!='initial_extraction':raise ValueError('Fresh initial-extraction output required')
    for name in CORE:
        with (paper/(name+'.csv')).open(encoding='utf-8-sig',newline='') as f:
            if any(csv.DictReader(f)):raise ValueError('Refusing to overwrite populated core tables; create an independent output')
    out=paper/'final_materialization'
    result=materialize(paper,paper/'extraction_plan.json',out)
    for p in out.iterdir():
        if p.suffix in ('.csv','.json'):shutil.copy2(p,paper/p.name)
    review=json.loads((paper/'paper_review.json').read_text(encoding='utf-8-sig'))
    plan=json.loads((paper/'extraction_plan.json').read_text(encoding='utf-8'))
    review.update(release_version=RELEASE_VERSION,pdf_page_count=len(plan['viewed_pages']),reviewed_pdf_pages=plan['viewed_pages'],
        reviewer='codex_semantic_extraction',review_status='pending',independent_review_status='pending',
        pending_items=['Source semantic mapping compiled; full evidence-contract review, ontology mapping and comparison eligibility remain pending.',
          'Source conflicts are retained, not extraction defects. Unreported errors are not imputed.'],
        full_text_crosscheck_complete=False,metadata_review_complete=False,inventory_complete=False)
    (paper/'paper_review.json').write_text(json.dumps(review,ensure_ascii=False,indent=2),encoding='utf-8')
    report=validate_paper(paper)
    audit=paper/'semantic_full_validation';audit.mkdir()
    (audit/'full_validation.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    result.update(finalized_at_utc=datetime.now(timezone.utc).isoformat(),local_finalize_seconds=time.monotonic()-started,
        errors=len(report['errors']),blockers=len(report['blockers']),structure_valid=report['structure_valid'],extraction_complete=report['extraction_complete'],
        source_accuracy_verified=False,analysis_ready=False)
    (paper/'finalization_result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    (paper/'summary.md').write_text(f'# {result["paper_id"]}\n\nCore observations: {result["row_counts"]["arm_observations"]}; table source cells: {result["table_source_cells"]}.\n\nSource-only semantic mapping expanded locally. Full validation: {result["errors"]} structural errors, {result["blockers"]} unresolved gates. No independent source approval; analysis_ready=false. Source conflicts remain in source_limitations.json and are not counted as script errors.\n',encoding='utf-8')
    return result
