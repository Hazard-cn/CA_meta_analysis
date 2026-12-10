"""Keep audit suggestions separate from mechanically demonstrable rubric mismatches."""
import argparse
from pathlib import Path
from v32_common import load,save
from v32_replay import latest_plan

def run(root):
    root=Path(root);rows=[]
    for path in sorted(root.glob('codex_audit/*/compare/response.json')):
        pid=path.parent.parent.name
        for i,finding in enumerate(load(path).get('findings',[])):
            disposition='model_source_supported_unadjudicated' if finding.get('certainty')=='source_supported' else 'uncertain'
            reason='Codex source-based finding; not an independently established true-error label'
            pointer=finding.get('plan_path','')
            pure=pointer in ('/figure_pages','plan.figure_pages','figure_pages','unparsed_response_not_a_usable_plan.figure_pages')
            folder=root/'extractions'/pid/finding['effort']
            planpath=latest_plan(folder)
            pending=load(planpath).get('figure_pending',[]) if planpath.exists() else []
            if pure and pending:
                disposition='interface_false_positive'
                reason='V3.2 deliberately leaves legacy figure_pages empty; figure_pending already carries the target queue. This finding only requests the obsolete field.'
            elif 'figure_pages' in pointer:
                disposition='mixed_finding_requires_scope_adjudication'
                reason='Contains a claim about legacy figure_pages, which is not the V3.2 queue. Other claims must be judged separately; do not count whole item as confirmed error.'
            rows.append({'paper_id':pid,'finding_index':i,'effort':finding['effort'],'disposition':disposition,
                         'reason':reason,'original_audit_file':str(path),'original_finding':finding})
    save(root/'summary/audit_dispositions.json',rows,overwrite=True)
    return rows

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot',type=Path,required=True)
    rows=run(p.parse_args().pilot)
    from collections import Counter
    print(dict(Counter(r['disposition'] for r in rows)))
