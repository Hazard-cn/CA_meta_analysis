"""Prepare an explicit cap policy offline; preparation is not paid approval."""
import argparse
import math
from pathlib import Path
from .util import CODE, RUN, MODEL, PLAN_SHA256, read, write, sha256, textfile, packed
from .budget import HardStop
from .packet import INPUT_MODE, PAGE_DPI

def validate_policy(policy):
    total,per=policy['total_cap_usd'],policy['per_paper_cap_usd']
    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<=0 for v in (total,per)) or per>total:
        raise HardStop('Invalid positive total/per-paper caps')
    required={'model':MODEL,'transport':'Standard','paper_slots':4,'allowed_providers':['openai'],
        'reasoning_effort':'medium','dense_figure_effort':'high','wave_openai_cap_usd':total,
        'combined_cap_cny':total*8,'usd_cny_budget_rate':8,'deepseek_per_paper_max_calls':0,'deepseek_per_paper_cap_cny':0,
        'plan_sha256':PLAN_SHA256,'max_source_cells_per_slice':60,'max_reconciliation_rounds':1,'max_rework_rounds':1,
        'hard_stop_http_codes':[400,401,402,403,404,422],'no_retry':True,'no_fallback':True,
        'input_mode':INPUT_MODE,'page_dpi':PAGE_DPI,'source_identification_model':MODEL,'ocr_allowed':False,
        'standard_prices_usd_per_million':{'input':1,'cached_input':.05,'cache_write':1.25,'output':5}}
    if any(policy.get(k)!=v for k,v in required.items()):raise HardStop('Policy contract mismatch')

def prepare_policy(total,per,run=RUN):
    run=Path(run)
    if any((run/p).exists() for p in ('STARTED.json','STOP_NEW_REQUESTS','ledgers/combined_budget.sqlite')):
        raise HardStop('Run already started/stopped; policy cannot be replaced')
    policy=read(run/'run_policy.json')
    decision=CODE.parent/'reports/redesign_v6_20261130/USER_DECISION_dev30_cap_confirmed.md'
    owner_confirmed=(total,per)==(65,4.5) and decision.is_file()
    approval=('Owner confirmed USD 65 total and USD 4.5 per paper; '+str(decision)) if owner_confirmed else 'pending; launcher requires explicit owner cap authorization arguments'
    policy.update(total_cap_usd=total,wave_openai_cap_usd=total,per_paper_cap_usd=per,
        combined_cap_cny=total*policy['usd_cny_budget_rate'],
        owner_paid_approval_record=approval)
    validate_policy(policy)
    manifest=read(run/'input_manifest.json');files=[];code=CODE.resolve()
    for item in manifest['files']:
        path=Path(item['path']).resolve()
        if path.is_relative_to(code):continue
        if not path.is_file() or path.stat().st_size!=item['bytes'] or sha256(path)!=item['sha256']:
            raise HardStop('Protected frozen input changed: '+str(path))
        files.append(item)
    if owner_confirmed and str(decision.resolve()) not in {str(Path(i['path']).resolve()) for i in files}:
        files.append({'path':str(decision.resolve()),'sha256':sha256(decision),'bytes':decision.stat().st_size})
    # Refresh only the authorized v6 implementation; never rebaseline protected
    # benchmark/Step 2/archive/source inputs after a mismatch.
    for path in sorted(CODE.rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts:
            files.append({'path':str(path.resolve()),'sha256':sha256(path),'bytes':path.stat().st_size})
    manifest['files']=sorted(files,key=lambda r:r['path'])
    write(run/'input_manifest.json',manifest)
    policy['input_manifest_sha256']=sha256(run/'input_manifest.json')
    write(run/'run_policy.json',policy);h=sha256(run/'run_policy.json')
    textfile(run/'run_policy.sha256',h+'\n')
    command=f"& 'C:/Python314/python.exe' -B -m extraction_v6.launch --policy-sha256 '{h}' --execute --authorize-total-usd {total:g} --authorize-per-paper-usd {per:g} --confirm-key-revoked"
    textfile(run/'RUN_COMMANDS.md',f'''# Prepared paid launcher, not launched

Prepared caps: USD {total:g} total and USD {per:g} per paper. {approval}. The matching authorization flags below are required at launch. Earlier exposed-key revocation remains required. This engineering task does not launch the pilot.

Policy SHA256: `{h}`.

```powershell
Set-Location '{CODE.parent.as_posix()}'
{command}
```

Startup checks the policy, stop/start markers and every frozen input before the hidden key prompt. No key is read from files or environment. Four paper slots refill as each paper finishes. Outstanding reservations count toward both caps. No retry, fallback, or duplicate dispatch.

Recognition inputs are only original PDFs, newly rendered {PAGE_DPI}-dpi pages and their native text. P1 Terra identifies all sources; no OCR text, archive boxes, archive IDs or archive crops are used. P2 includes all pages spanned by each source, with full-page context for optional padded model boxes. Image-only evidence is separately flagged and counted.

P1 returns compact per-source dimension lists and explicit exclusions. Code expands and checks every count before freezing. Complete offline capacity scenarios and token-proxy margins are in fix_r2/inventory_capacity.json. A provider response ending at its output ceiling is flagged output_saturated and fails that paper without retry.

Type the key only when the hidden prompt is visible.

Offline startup check (no key prompt or provider calls):

```powershell
& 'C:/Python314/python.exe' -B -m extraction_v6.launch --policy-sha256 '{h}'
```

All scope defaults are provisional. source_accuracy_verified=false; analysis_ready=false.
''')
    if (run/'cost_estimate.json').exists():
        estimate=read(run/'cost_estimate.json')
        estimate.update(max_per_paper_usd=per,total_cap_usd=total)
        estimate['cap_comparison']={'first_pass_total_exceeds_cap':estimate['first_pass_total_usd']>total,
            'all_rework_total_exceeds_cap':estimate['all_rework_total_usd']>total,
            'papers_above_per_paper_cap':[{'paper_id':e['paper_id'],'first_pass_usd':e['first_pass_usd'],'all_rework_usd':e['all_rework_usd']}
                for e in estimate['papers'] if e['all_rework_usd']>per],
            'owner_confirmed_caps':owner_confirmed}
        write(run/'cost_estimate.json',estimate)
        textfile(run/'COST_ESTIMATE.md',f'''# Provisional packet-size cost estimate

Current original-PDF page-allowance estimate: first pass USD {estimate['first_pass_total_usd']:.4f}; all-rework scenario USD {estimate['all_rework_total_usd']:.4f}. This is an offline estimate, not a measured cost or a hard bound.

Prepared caps: USD {total:g} total and USD {per:g} per paper, including outstanding maximum-cost reservations. {approval}.

{estimate['assumptions']}

Cap comparison: {packed(estimate.get('cap_comparison',{}))}. Caps follow the owner decision when confirmed.

Per-paper estimates remain in cost_estimate.json. Provider calls: 0. source_accuracy_verified=false; analysis_ready=false.
''')
        commands=(run/'RUN_COMMANDS.md').read_text('utf8')
        textfile(run/'RUN_COMMANDS.md',commands+'\nOffline estimate versus prepared caps: '+packed(estimate.get('cap_comparison',{}))+'. If an estimated scenario exceeds the caps, report the discrepancy; do not launch or raise caps automatically.\n')
    return h

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--total-usd',type=float,required=True)
    parser.add_argument('--per-paper-usd',type=float,required=True);args=parser.parse_args()
    h=prepare_policy(args.total_usd,args.per_paper_usd)
    print(packed({'policy_sha256':h,'total_cap_usd':args.total_usd,'per_paper_cap_usd':args.per_paper_usd,
                  'owner_confirmation':read(RUN/'run_policy.json')['owner_paid_approval_record'],'provider_calls':0}))

if __name__=='__main__':main()
