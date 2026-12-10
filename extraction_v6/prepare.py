"""Zero-network preparation, input freezing and packet-size cost estimates."""
import argparse
import ast
import csv
import math
from pathlib import Path
import fitz
from .util import ROOT, CODE, RUN, BENCHMARK, STEP2, PLAN_SHA256, MODEL, PROVISIONAL, sha256, read, write, textfile, packed
from .packet import build_packet, page_text, full_text, INPUT_MODE, PAGE_DPI
from .prompts import rules
from .budget import maximum_cost
from .compact import size_profile, OUTPUT_CEILING

def image_tokens(path):
    pix=fitz.Pixmap(path)
    w,h=pix.width,pix.height
    scale=min(1,2048/max(w,h));w*=scale;h*=scale
    scale=768/min(w,h);w*=scale;h*=scale
    return 85+170*math.ceil(w/512)*math.ceil(h/512)

def estimate(packet):
    native=full_text(packet);rule_tokens=math.ceil(len(rules().encode())/4)
    text_tokens=math.ceil(len(native.encode())/4)
    pages_image_tokens=sum(image_tokens(p['image_path']) for p in packet['pages'])
    # This is a page-count cost allowance, never a source-identification pass.
    # Only P1 creates a source registry. Actual source/cell counts are unknown.
    import re
    source_est=[]
    for p in packet['pages']:
        tokens=re.findall(r'\b\d+(?:\.\d+)?\b',page_text(packet,p['physical_page']))
        cells=max(10,math.ceil(len(tokens)/4)) if p['native_text_present'] else 60
        chunks=math.ceil(cells/60)
        source_est.append({'physical_page':p['physical_page'],'kind':'unknown_until_P1','estimated_cells':cells,'estimated_chunks':chunks,
            'image_tokens_estimated':2*image_tokens(p['image_path']),
            'page_text_tokens_estimated':math.ceil(len(page_text(packet,p['physical_page']).encode())/4)})
    estimated_cells=sum(s['estimated_cells'] for s in source_est)
    profile=size_profile(estimated_cells,len(packet['pages']))
    inventory_output=profile['required_output_tokens_proxy']
    # Do not clamp an oversized response into an apparently feasible estimate.
    # Every prepared scenario is sized with complete compact schema metadata.
    blind_output=profile['blind_required_output_tokens_proxy']
    first_input=2*(rule_tokens+text_tokens+pages_image_tokens)
    first_output=inventory_output+blind_output
    extraction_input=0;extraction_output=0;chunks=0
    for s in source_est:
        count=s['estimated_chunks'];chunks+=count
        payload=rule_tokens+s['image_tokens_estimated']+s['page_text_tokens_estimated']+2500+min(s['estimated_cells'],60)*100
        extraction_input+=2*count*payload
        extraction_output+=2*count*min(16384,300+min(s['estimated_cells'],60)*135)
    low=(first_input+extraction_input+5*(first_output+extraction_output))/1e6
    # One inventory reconciliation + all located source slices repaired once, full original conversation counted.
    rework_input=rule_tokens+text_tokens+pages_image_tokens+inventory_output+blind_output+2500
    rework_output=inventory_output
    for s in source_est:
        rework_input+=s['estimated_chunks']*(rule_tokens+s['image_tokens_estimated']+s['page_text_tokens_estimated']+2500+min(s['estimated_cells'],60)*400)
        rework_output+=s['estimated_chunks']*min(16384,300+min(s['estimated_cells'],60)*135)
    return {'paper_id':packet['paper_id'],'pages':len(packet['pages']),'source_count':'unknown_until_P1',
        'native_text_bytes':len(native.encode()),'page_image_bytes':sum(Path(p['image_path']).stat().st_size for p in packet['pages']),
        'crop_image_bytes':0,'rule_tokens_estimated':rule_tokens,
        'image_tokens_estimated':pages_image_tokens,'estimated_cell_count':estimated_cells,'estimated_source_slices':chunks,
        'inventory_capacity':{k:v for k,v in profile.items() if k!='inventory'},
        'output_saturation_risk':profile['output_saturation_risk'],
        'first_pass_input_tokens':int(first_input+extraction_input),'first_pass_output_tokens':first_output+extraction_output,
        'first_pass_usd':low,'all_rework_usd':low+(rework_input+5*rework_output)/1e6,
        'initial_inventory_max_reservation_estimate_usd':maximum_cost(rule_tokens+text_tokens+pages_image_tokens,32768),
        'page_allowances':source_est,'input_mode':INPUT_MODE,'page_dpi':PAGE_DPI,'scope_status':'provisional'}

def prepare():
    RUN.mkdir(parents=True,exist_ok=True)
    if any((RUN/p).exists() for p in ('STARTED.json','STOP_NEW_REQUESTS','ledgers/combined_budget.sqlite')):
        raise ValueError('Run already started/stopped; no input re-preparation')
    old=read(RUN/'input_manifest.json') if (RUN/'input_manifest.json').exists() else {'files':[]}
    previous={str(Path(i['path']).resolve()):i for i in old['files']}
    prior_policy=read(RUN/'run_policy.json') if (RUN/'run_policy.json').exists() else {}
    total,per=prior_policy.get('total_cap_usd',45),prior_policy.get('per_paper_cap_usd',4.5)
    selection=read(BENCHMARK/'selection.json')['papers']
    if len(selection)!=30 or len({p['paper_id'] for p in selection})!=30: raise ValueError('Dev-30 selection is not 30 unique papers')
    inputs=set(); packets=[]; estimates=[]
    for paper in selection:
        packet,paths=build_packet(paper,RUN/'packets'/paper['paper_id'])
        inputs.update(paths);packets.append(packet);estimates.append(estimate(packet))
        print(f"prepared {paper['paper_id']}: {len(packet['pages'])} original-PDF pages at {PAGE_DPI} dpi; source registry deferred to P1",flush=True)
    inputs.update(p for p in (ROOT/'production_extraction/config').glob('*') if p.is_file())
    inputs.update(p for p in BENCHMARK.glob('*') if p.is_file())
    inputs.update([ROOT/'production_extraction/docs/CODING_MANUAL.md',ROOT/'production_extraction/codebook/outcome_ontology.csv',
        ROOT/'production_extraction/codebook/controlled_vocabulary.csv',
        ROOT/'reports/redesign_v6_20261130/USER_DECISION_dev30_gpt_pilot.md',
        ROOT/'reports/v5_11_part_C_20261130/coordinator/USER_DECISION_rule_resolution.md',STEP2/'tools/export/scores.json'])
    for name in ('step2_align.py','step2_common.py','step2_normalize.py'):
        inputs.add(STEP2/'tools'/name)
    # build_packet returns only original PDFs and freshly derived page files.
    # Never glob legacy crop directories into the new manifest.
    inputs.update(p for p in CODE.rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    for p in inputs:
        resolved=p.resolve();prior=previous.get(str(resolved))
        if prior and not (resolved.is_relative_to(RUN) or resolved.is_relative_to(CODE)):
            if resolved.stat().st_size!=prior['bytes'] or sha256(resolved)!=prior['sha256']:
                raise ValueError('Protected frozen input changed: '+str(resolved))
    files=[{'path':str(p.resolve()),'sha256':sha256(p),'bytes':p.stat().st_size} for p in sorted(inputs)]
    manifest={'files':files,'selected_paper_ids':[p['paper_id'] for p in selection],**PROVISIONAL}
    write(RUN/'input_manifest.json',manifest)
    policy={'wave_id':'v6_dev30_pilot_20261130','allowed_paper_ids':[p['paper_id'] for p in selection],
        'allowed_providers':['openai'],'model':MODEL,'transport':'Standard','reasoning_effort':'medium','dense_figure_effort':'high',
        'paper_slots':4,'wave_openai_cap_usd':total,'total_cap_usd':total,'per_paper_cap_usd':per,
        'combined_cap_cny':total*8,'usd_cny_budget_rate':8,'deepseek_per_paper_max_calls':0,'deepseek_per_paper_cap_cny':0,
        'input_mode':INPUT_MODE,'page_dpi':PAGE_DPI,'source_identification_model':MODEL,'ocr_allowed':False,
        'input_manifest_sha256':sha256(RUN/'input_manifest.json'),'plan_sha256':PLAN_SHA256,
        'max_source_cells_per_slice':60,'max_reconciliation_rounds':1,'max_rework_rounds':1,
        'owner_paid_approval_record':'pending; launcher requires explicit owner cap authorization arguments',
        'hard_stop_http_codes':[400,401,402,403,404,422], 'no_retry':True, 'no_fallback':True,
        'standard_prices_usd_per_million':{'input':1,'cached_input':.05,'cache_write':1.25,'output':5},**PROVISIONAL}
    write(RUN/'run_policy.json',policy)
    policy_hash=sha256(RUN/'run_policy.json')
    textfile(RUN/'run_policy.sha256',policy_hash+'\n')
    summary={'papers':estimates,'first_pass_total_usd':sum(e['first_pass_usd'] for e in estimates),
        'all_rework_total_usd':sum(e['all_rework_usd'] for e in estimates),
        'mean_first_pass_usd':sum(e['first_pass_usd'] for e in estimates)/30,
        'mean_all_rework_usd':sum(e['all_rework_usd'] for e in estimates)/30,
        'assumptions':'No OCR or archive source counts. Fresh 240-dpi original-PDF pages. UTF-8 bytes/4 native text tokens; high-detail 85+170 per 512px tile estimate with 2048/768 resizing. Cost allowance: one unknown source per physical page, at least 10 cells or native numeric tokens/4, and 60 cells for image-only pages; up to 60 cells/slice. Each page allowance includes a full page plus an optional crop budgeted as another full page. P1 may identify fewer or more sources and multi-page tables; allowances are not a target registry. All-rework scenario includes one inventory reconciliation and one repair per estimated slice. Actual token count and atomic reservations remain mandatory. These scenarios are not a price quote or a hard upper bound.',
        'input_mode':INPUT_MODE,'page_dpi':PAGE_DPI,'estimate_basis':'original_pdf_page_allowance_no_ocr',
        'max_per_paper_usd':per,'total_cap_usd':total,'provider_calls':0,**PROVISIONAL}
    summary['cap_comparison']={'first_pass_total_exceeds_cap':summary['first_pass_total_usd']>total,
        'all_rework_total_exceeds_cap':summary['all_rework_total_usd']>total,
        'papers_above_per_paper_cap':[{'paper_id':e['paper_id'],'first_pass_usd':e['first_pass_usd'],'all_rework_usd':e['all_rework_usd']}
            for e in estimates if e['all_rework_usd']>per], 'caps_changed':False}
    write(RUN/'cost_estimate.json',summary)
    write(RUN/'no_ocr/input_rebuild.json',{'previous_manifest_file_count':len(old['files']),
        'current_manifest_file_count':len(files),'removed_input_paths':sorted(set(previous)-{i['path'] for i in files}),
        'removed_inputs_read':False,'original_pdf_count':len(packets),'page_count':sum(len(p['pages']) for p in packets),
        'image_only_page_count':sum(not page['native_text_present'] for p in packets for page in p['pages']),
        'input_mode':INPUT_MODE,'source_registry_origin':'P1_model_answer_only','provider_calls':0})
    from .prepare_policy import prepare_policy
    policy_hash=prepare_policy(total,per)
    return policy_hash,summary

if __name__=='__main__':
    h,s=prepare();print(packed({'policy_sha256':h,'estimated_first_pass_total_usd':s['first_pass_total_usd'],'estimated_all_rework_total_usd':s['all_rework_total_usd']}))
