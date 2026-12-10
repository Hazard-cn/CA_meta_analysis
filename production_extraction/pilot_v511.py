"""Prepare or explicitly dispatch the later capped v5.11 pilot. No inventory/table/figure reads."""
import argparse, concurrent.futures, copy, hashlib, json, os, shutil, subprocess
from pathlib import Path

BASE=Path(__file__).resolve().parent
ROOT=BASE.parent
def load(p):return json.loads(Path(p).read_text('utf-8-sig'))
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def policy_for(selection):
    return dict(wave_id='v511_parts_B_C',allowed_paper_ids=[e['paper']['paper_id'] for e in selection['papers']],
                allowed_providers=['deepseek'],combined_cap_cny=5,request_start_tariff_ceiling=True,
                combined_offpeak_cap_cny=5,combined_peak_cap_cny=8,wave_openai_cap_usd=0,usd_cny_budget_rate=8,
                deepseek_per_paper_max_calls=20,deepseek_per_paper_cap_cny=1.2,
                deepseek_per_paper_offpeak_cap_cny=1.2,deepseek_per_paper_peak_cap_cny=2.4,
                prefer_offpeak=True,deepseek_concurrency=3,
                per_paper_cap_source='reports/production_terminal_blind3_v57_20261125/run_policy.json:11-12,26-27',
                tariff_ceiling_source='.orca-team/specs/v511-execution-clarifications.md:Request-start tariff',
                budget_reset_allowed=False,part_c_reopens_same_ledger=True)

def prepare(selection_path,out):
    from offline_replay import validate_output
    from flag_rules import config_error
    selection=load(selection_path);out=Path(out).resolve()
    protected=[BASE,ROOT/'data',ROOT/'materials',ROOT/'archive',Path(selection_path).parent]
    protected.extend(Path(e['source_folder']) for e in selection['papers'])
    validate_output(out,protected)
    for path,expected in {**selection['source_hashes'],**selection.get('selected_source_hashes',{})}.items():
        if digest(path)!=expected:config_error('Pilot source selection changed: '+path)
    for entry in selection['papers']:
        src=Path(entry['source_folder'])
        for name in ('source_bundle.json','inventory.json','text_done.json'):
            if not (src/name).is_file():config_error('Required pilot archive missing: '+str(src/name))
    out.mkdir(parents=True,exist_ok=True)
    from common import save
    policy=policy_for(selection);p=out/'run_policy.json'
    if p.exists() and load(p)!=policy:config_error('Existing B/C policy differs; refusing ledger reset')
    if not p.exists():save(p,policy)
    save(out/'wave_manifest.json',{'papers':[e['paper'] for e in selection['papers']]})
    before={}
    for entry in selection['papers']:
        src=Path(entry['source_folder']);dest=out/'papers'/entry['paper']['paper_id']
        dest.mkdir(parents=True,exist_ok=True)
        for path in src.rglob('*'):
            if path.is_file():before[str(path.resolve())]=digest(path)
        for name in ('source_bundle.json','inventory.json','inventory_raw.json','text_done.json','vision_done.json','frozen_figure_slots.json','reading_results.json'):
            if (src/name).exists() and not (dest/name).exists():shutil.copy2(src/name,dest/name)
        if not (dest/'text_parts').exists():shutil.copytree(src/'text_parts',dest/'text_parts')
    original=out/'protected_archive_hashes.json'
    if original.exists() and load(original)!=before:config_error('Pilot archived inputs changed')
    if not original.exists():save(original,before)
    return selection,policy

def write_blank_sheets(out,paper,inv,b,metadata,bd):
    from metadata_bd import GROUPS
    from assemble import csv_write
    pid=paper['production_id'];dest=Path(out)
    meta=[];coordinate=[];support=[]
    for group,(idkey,registry,fields) in GROUPS.items():
        found={r[idkey]:r for r in metadata.get('data',{}).get(group,[])}
        entities=[r for r in inv.get(registry,[]) if group!='soc_metrics' or r.get('outcome_domain')=='SOC']
        if group=='experiments' and inv.get('site_registry'):entities=[]
        for entity in entities:
            value=found.get(entity[idkey],{});prov=value.get('provenance',[])
            for key in fields:meta.append(dict(entity=group,entity_id=entity[idkey],field=key,value=value.get(key),evidence_quote=' | '.join(p['quote'] for p in prov),page='|'.join(str(p.get('physical_page','')) for p in prov)))
            if group in ('sites','experiments'):
                coordinate.append(dict(entity=group,entity_id=entity[idkey],printed_string=entity.get('coordinates_printed'),latitude=entity.get('latitude'),longitude=entity.get('longitude'),coordinate_precision=entity.get('coordinate_precision'),geocode_candidates=entity.get('geocode_candidates',[]),land_check=entity.get('land_check')))
    for row in bd.get('data',{}).get('observations',[]):support.append(dict(row_type='extracted_bd',**{k:v for k,v in row.items() if k not in ('status','correct_value','note')}))
    for asset in b['assets']:
        if asset['kind']=='table':support.append(dict(row_type='table_presence_check',source_region_id=asset['region_id'],physical_page=asset['physical_page'],bd_present_but_not_extracted=''))
    paths=[]
    for name,rows in (('metadata',meta),('coordinates',coordinate),('bd',support)):
        for row in rows:row.update(status='',correct_value='',note='')
        path=dest/(name+'_'+pid+'.csv');csv_write(path,rows,list(dict.fromkeys(k for r in rows for k in r)) or ['status','correct_value','note']);paths.append(str(path))
    return paths

def compare_before(selection,run,before_root):
    from common import save
    from assemble import csv_write
    changed=[];summaries=[]
    tiers=('mean_tier_pass','n_weighted_tier_pass','var_weighted_tier_pass','default_analysis_filter')
    for i,e in enumerate(selection['papers']):
        pid=e['paper']['paper_id'];old=load(Path(before_root)/('six' if i<6 else 'four')/'papers'/pid/'pairs.json');new=load(run/'papers'/pid/'pairs.json')
        key=lambda r:(r['comparison_id'],r['treatment_observation_id'],r['control_observation_id'])
        a={key(r):r for r in old};b={key(r):r for r in new}
        for k in sorted(a.keys()|b.keys()):
            x,y=a.get(k,{}),b.get(k,{})
            if any(x.get(t)!=y.get(t) for t in tiers) or x.get('contrast_route')!=y.get('contrast_route'):
                changed.append(dict(paper_id=pid,comparison_key=k,old_flags=x.get('flag_codes'),new_flags=y.get('flag_codes'),old_tiers={t:x.get(t) for t in tiers},new_tiers={t:y.get(t) for t in tiers},old_route=x.get('contrast_route'),new_route=y.get('contrast_route'),cause='metadata_derived_components_or_active_flags'))
        summaries.append(dict(paper_id=pid,production_id=e['paper']['production_id'],before={t:sum(r.get(t,False) for r in old) for t in tiers},after={t:sum(r.get(t,False) for r in new) for t in tiers}))
    save(run/'changed_pairs.json',changed);csv_write(run/'delivery/changed_pairs.csv',changed);save(run/'before_after.json',summaries)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--selection',required=True);parser.add_argument('--out',required=True);parser.add_argument('--before-root',required=True)
    parser.add_argument('--execute',action='store_true',help='Only after independent review; dispatches metadata/BD using the shared B/C ledger')
    args=parser.parse_args();out=Path(args.out).resolve();os.environ['CA_PRODUCTION_RUN']=str(out)
    from flag_rules import config_error
    selected=load(args.selection)
    if args.execute and out!=Path(selected['pilot_run_root']).resolve():config_error('Part B/C must reopen its canonical shared run root')
    selection,policy=prepare(args.selection,out)
    from common import Budget, BudgetStop, ds_client, save
    from metadata_bd import run_call, failure
    from assemble import assemble_one,aggregate
    from flag_rules import config_error
    if not args.execute:
        save(out/'preparation_manifest.json',dict(api_calls=0,cny=0,usd=0,source_accuracy_verified=False,policy=policy,pilot_sheets_generated=False))
        print('Prepared inputs/policy only; no extraction API calls or real pilot sheets.');return
    # This one run path and ledger must be reused by Part C, never copied or reset.
    budget=Budget()
    def process(entry):
        paper=entry['paper'];pid=paper['paper_id'];folder=out/'papers'/pid
        inv=load(folder/'inventory.json');b=load(folder/'source_bundle.json');client=None
        if not (folder/'metadata_raw.json').exists() or any(m.get('outcome_domain')=='SOC' for m in inv.get('metric_registry',[])) and not (folder/'bd_raw.json').exists():client=ds_client()
        try:
            meta=run_call(client,pid,'metadata',inv,b,folder)
            bd=run_call(client,pid,'bd',inv,b,folder)
        except BudgetStop as exc:  # except-class: technical
            save(folder/'runner_error.json',failure(pid,'metadata_bd',pid,type(exc).__name__,str(exc)))
            save(out/'pilot_stop.json',dict(type=type(exc).__name__,error=str(exc)))
            (out/'STOP_NEW_REQUESTS').write_text(str(exc),encoding='utf8')
            assemble_one(paper)
            return
        assemble_one(paper)
    with concurrent.futures.ThreadPoolExecutor(max_workers=policy['deepseek_concurrency']) as pool:
        for result in pool.map(process,selection['papers']):pass
    aggregate()
    for e in selection['papers']:
        folder=out/'papers'/e['paper']['paper_id']
        write_blank_sheets(out/'check',e['paper'],load(folder/'inventory.json'),load(folder/'source_bundle.json'),load(folder/'metadata_raw.json') if (folder/'metadata_raw.json').exists() else {},load(folder/'bd_raw.json') if (folder/'bd_raw.json').exists() else {})
    compare_before(selection,out,args.before_root)
    mismatches=[p for p,h in load(out/'protected_archive_hashes.json').items() if digest(p)!=h]
    if mismatches:config_error('Read-only pilot archives changed: '+str(mismatches))
    save(out/'pilot_manifest.json',dict(code_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),ledger=str(out/'ledgers/combined_budget.sqlite'),costs=budget.totals(),protected_mismatches=mismatches,source_accuracy_verified=False,analysis_ready=False,stop_after_part_B=True))

if __name__=='__main__':main()
