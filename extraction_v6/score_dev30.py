"""Offline Dev-30 scorer; frozen benchmark rows and alignment logic are read-only."""
import argparse
import csv
import json
import math
import re
import sys
import random
import hashlib
from collections import Counter, defaultdict
from pathlib import Path
from .util import BENCHMARK, STEP2, RUN, PROVISIONAL, read, write, textfile, packed
from .checks import units
from .crop_scope import sampled_crop, TARGET
from .outcomes import canonical_outcome

# Only the frozen offline alignment functions are imported; no exporter main is run.
sys.path.insert(0,str(STEP2/'tools'))
from step2_align import arms_match as legacy_arms_match, arm_identity, years, depth_cm
from step2_normalize import canon
from step2_common import same

CORE=('treatment_mean_standard','control_mean_standard','treatment_n','control_n','treatment_sd_standard','control_sd_standard')
MATCHER_VERSION='score2-free-text-v2'

def metric(n,d,unknown=0,basis=''):
    return {'numerator':n,'denominator':d,'rate':n/d if d else None,'not_assessed':unknown,
            'lower':n/(d+unknown) if d+unknown else None,
            'upper':(n+unknown)/(d+unknown) if d+unknown else None,'basis':basis}

def num(v):
    if v in (None,'') or isinstance(v,bool): return None
    try:
        f=float(v)
        return f if math.isfinite(f) else None
    except (ValueError,TypeError): return None

def descriptor(pair):
    outcome=pair.get('outcome_metric') or pair.get('outcome') or pair.get('outcome_domain','')
    mapped=canonical_outcome(outcome, str(pair.get('measurement_basis') or ''),
        pair.get('outcome_domain',''),pair.get('carbon_pool',''),pair.get('carbon_pool_label',''))
    outcome=mapped['outcome'];domain=mapped['outcome_domain'];basis=mapped['measurement_basis']
    pool=mapped['carbon_pool'];label=mapped['carbon_pool_label'];efficiency=mapped['efficiency_definition']
    depth=pair.get('depth')
    if depth is None:
        top,bottom=pair.get('soil_depth_top_cm'),pair.get('soil_depth_bottom_cm')
        depth=f'{top}-{bottom} cm' if top not in ('',None) and bottom not in ('',None) else ''
    agg=pair.get('aggregation_basis',pair.get('aggregation_level','cell'))
    if agg=='marginal': agg='labelled_marginal'
    return {**mapped,'outcome':outcome,'treatment_label':pair.get('treatment_label',pair.get('treatment_arm_label','')),
            'control_label':pair.get('control_label',pair.get('control_arm_label','')),
            'year_or_season':pair.get('year_or_season',str(pair.get('year') or '')+' '+str(pair.get('season') or '')),
            'depth':depth,'aggregation_basis':agg,'measurement_basis':basis,
            'crop':sampled_crop(pair.get('crop',pair.get('crop_name','')))[0],'timepoint':pair.get('timepoint',''),
            'carbon_pool':pool,'carbon_pool_label':label,'outcome_domain':domain,'efficiency_definition':efficiency,
            'site':pair.get('site') or pair.get('site_name_reported') or pair.get('site_name',''),
            'experiment':pair.get('experiment') or pair.get('experiment_name',''),
            'experiment_id':pair.get('experiment_id'),'site_id':pair.get('site_id'),
            'timepoint_scope':pair.get('timepoint_scope',''),'crop_phase':pair.get('crop_phase','')}

def crop_name(value):
    text=canon(sampled_crop(value)[0])
    aliases={'corn':'maize','soybeans':'soybean','oat':'oats','millets':'millet'}
    names={aliases.get(m.group().lower(),m.group().lower()) for m in TARGET.finditer(text)}
    return next(iter(names)) if len(names)==1 else None


def arms_match(left,right,field):
    if legacy_arms_match(left,right,field): return True
    a,aa,sa=arm_identity(left.get(field),left.get('crop'))
    b,ab,sb=arm_identity(right.get(field),right.get('crop'))
    smaller=a if len(a)<=len(b) else b
    return bool(a and b and (a<=b or b<=a) and aa==ab and sa==sb
                and (len(smaller)>=2 or aa))


PLACE_STOPWORDS=set(('experimental experiment experiments station field fields farm farms research '
    'plot plots near centre center institute institution trial trials long term agricultural agriculture '
    'agronomic agronomy training university of the at in a an and site sites location located').split())
UNKNOWN={'','unclear','unknown','not_reported','not reported','not_applicable','not applicable','none'}


def place_tokens(value):
    if canon(value) in UNKNOWN: return frozenset()
    return frozenset(re.findall(r'[^\W_]+',canon(value)))-PLACE_STOPWORDS


def place_match(a,b):
    a,b=place_tokens(a),place_tokens(b)
    return not a or not b or a<=b or b<=a


def explicit_basis(d):
    """Only positive, explicit scientific distinctions; no reported/unclear tag."""
    text=canon(d['measurement_basis']).replace('_',' ')
    # Do not turn 'no equivalent soil mass correction' into an ESM assertion.
    text=re.sub(r'\b(?:no|without|not using)\s+(?:an?\s+)?(?:equivalent soil mass|esm)(?:\s+correction)?','',text)
    return {
        'depth_basis': 'esm' if re.search(r'equivalent soil mass|\besm\b',text) else 'fixed_depth' if re.search(r'fixed.depth',text) else None,
        'water_basis': next((v for v in ('volumetric','gravimetric','storage') if v in text),None) if d['outcome_domain']=='SWC' else None,
        'change_basis': 'change' if re.search(r'\bchange\b|baseline.relative',text) else 'level' if re.search(r'\blevel\b',text) else None,
        'rate_basis': 'rate' if re.search(r'\brate\b',text) else 'stock' if re.search(r'\bstock\b',text) else None,
    }


def first_blocking_rule(a,b,disambiguate=()):
    """Directional: a is a candidate, b a reference. Values never select edges."""
    domain=a['outcome_domain']
    if domain!=b['outcome_domain'] or any(d['mapping_status']=='conflict' or d['outcome_domain']=='unresolved' for d in (a,b)):
        return 'outcome_domain'
    ma,mb=a['outcome_metric'],b['outcome_metric']
    if domain=='SWC':
        if ma not in UNKNOWN and mb not in UNKNOWN and ma!=mb:return 'SWC_metric'
    elif domain in ('WUE','NUE'):
        ea,eb=a['efficiency_definition'],b['efficiency_definition']
        if ea and eb and not ea.startswith('unresolved:') and not eb.startswith('unresolved:') and ea!=eb:
            return 'efficiency_definition'
    elif ma!=mb:return 'outcome_metric'
    ba,bb=explicit_basis(a),explicit_basis(b)
    for key in ba:
        if ba[key] and bb[key] and ba[key]!=bb[key]:return 'basis:'+key
    ya,yb=years(a),years(b)
    if ya!=yb and not (yb[0]=='years' and ya[0]!='years'):return 'year'
    da,db=depth_cm(a['depth']),depth_cm(b['depth'])
    if da is None or db is None or da!=db:return 'depth'
    if canon(a['aggregation_basis'])!=canon(b['aggregation_basis']):return 'aggregation_basis'
    for key in ('treatment_label','control_label'):
        if not arms_match(a,b,key):return 'arms:'+key
    ca,cb=crop_name(a['crop']),crop_name(b['crop'])
    if ca and cb and ca!=cb:return 'crop'
    if domain=='SOC':
        pa,pb=a['carbon_pool'],b['carbon_pool']
        specific_a=pa not in UNKNOWN|{'bulk_soil'}
        specific_b=pb not in UNKNOWN|{'bulk_soil'}
        if (pa=='bulk_soil' and specific_b) or (pb=='bulk_soil' and specific_a):return 'field:carbon_pool'
        if specific_a and specific_b:
            if pa!=pb:return 'field:carbon_pool'
            la,lb=canon(a['carbon_pool_label']),canon(b['carbon_pool_label'])
            if la not in UNKNOWN and lb not in UNKNOWN and la!=lb:return 'field:carbon_pool_label'
    if a['crop_phase'] and b['crop_phase'] and canon(a['crop_phase'])!=canon(b['crop_phase']):return 'field:crop_phase'
    for x,y in ((a,b),(b,a)):
        if x['timepoint_scope']=='repeated_measures' and y['timepoint_scope'] and y['timepoint_scope']!='repeated_measures':return 'timepoint_scope'
        if x['timepoint_scope']=='repeated_measures' and y['timepoint'] and canon(y['timepoint']) not in ('repeated_measures','season','seasonal','average','overall',''):return 'timepoint'
    for key in disambiguate:
        if not place_match(a[key],b[key]):return 'field:'+key
    return None


def compatible(a,b):
    # Paper-level site/experiment disambiguation belongs to alignment_graph.
    return first_blocking_rule(descriptor(a),descriptor(b)) is None


def alignment_graph(pairs,allrefs):
    pd=[descriptor(p) for p in pairs]
    rd={r['id']:descriptor(r['comparison']) for r in allrefs.values()}
    bypaper=defaultdict(list)
    for i,p in enumerate(pairs):bypaper[p['paper_id']].append(i)
    included=defaultdict(list)
    for r in allrefs.values():
        if r.get('included'):included[r['paper_id']].append(rd[r['id']])
    contexts={}
    for pid,ds in included.items():
        contexts[pid]={}
        for key in ('site','experiment'):
            names=sorted({d[key] for d in ds if place_tokens(d[key])})
            contexts[pid][key]=('multiple' if any(not place_match(x,y) for x in names for y in names)
                                else 'single' if names else 'empty')
    initial={rid:[i for i in bypaper[r['paper_id']] if first_blocking_rule(pd[i],rd[rid]) is None]
             for rid,r in allrefs.items()}
    reverse=Counter(i for candidates in initial.values() for i in candidates)
    fields={};graph={}
    for rid,candidates in initial.items():
        context=contexts.get(allrefs[rid]['paper_id'],{})
        ambiguous=len(candidates)>1 or any(reverse[i]>1 for i in candidates)
        # A single named site/experiment never blocks. Empty sides are wildcards.
        fields[rid]=[k for k in ('site','experiment') if context.get(k)=='multiple'
                     or (context.get(k)!='single' and ambiguous)]
        graph[rid]=[i for i in candidates if first_blocking_rule(pd[i],rd[rid],fields[rid]) is None]
    return graph,fields,pd,rd,contexts

def reference_scalars(reference, comparison, issues=None):
    d=descriptor(comparison);domain=d['outcome_domain'];name=d['outcome'].casefold()
    basis=(name+' '+d['measurement_basis']).casefold()
    metric_name='grain_dry' if domain=='Yield' else d['outcome']
    if domain=='SWC':
        metric_name='volumetric' if 'volum' in basis else 'gravimetric' if 'gravimetric' in basis else 'profile_storage_mm' if 'storage' in name else 'unclear'
    out={}; known=set()
    for side in ('treatment','control'):
        for suffix in ('mean_standard','n','sd_standard'):
            key=side+'_'+suffix
            options=[key]
            if suffix=='mean_standard': options += [side+'_mean_raw',side+'_mean_reported',side+'_mean',side+'_mean_value']
            if suffix=='sd_standard': options += [side+'_sd_raw',side+'_sd']
            if suffix=='n': options += ['n']
            existing=next((k for k in options if k in reference),None)
            if existing is None:
                if issues is not None:issues.append({'field':key,'reason':'reference field absent'})
                continue
            value=num(reference[existing])
            if value is None:
                if reference[existing] in (None,''):out[key]=None;known.add(key)
                elif issues is not None:issues.append({'field':key,'reason':'nonnumeric reference value','source_field':existing})
                continue
            if suffix=='n':out[key]=value;known.add(key);continue
            # A standard field uses its standard unit only; a raw field uses
            # its reported unit only. Both convert once to the v6 target unit.
            if existing.endswith('_standard'):
                unit=reference.get(side+'_unit_standard') or reference.get('unit_standard')
            else:
                unit=reference.get(side+'_unit_raw') or reference.get('unit_reported') or reference.get('unit')
            _,factor=units(domain,metric_name,str(unit or ''))
            if factor is not None:out[key]=value*factor;known.add(key)
            elif issues is not None:issues.append({'field':key,'reason':'unsupported or absent unit/basis','source_field':existing,'unit':unit,'metric':metric_name})
    return out,known

def scalar_result(pair,ref):
    values,known=reference_scalars(ref['values'],ref['comparison'])
    # Both versions use their declared standard units, converted once to the
    # same targets. Old synthetic fixtures omit units and already use targets.
    actual_values,actual_known=reference_scalars(pair,pair)
    has_units=any(pair.get(k) for k in ('unit_standard','treatment_unit_standard','control_unit_standard'))
    slots=[]
    for key in CORE:
        actual=actual_values.get(key) if has_units else num(pair.get(key)); expected=values.get(key)
        if key not in known or (has_units and key not in actual_known and num(pair.get(key)) is not None): status='unknown'
        elif actual is None and expected is None: status='both_missing'
        elif actual is None or expected is None: status='wrong'
        else: status='correct' if math.isclose(actual,expected,rel_tol=.0001,abs_tol=1e-8) else 'wrong'
        slots.append({'field':key,'status':status,'actual':actual,'reference':expected})
    complete=all(s['status'] in ('correct','both_missing') for s in slots) and any(s['status']=='correct' for s in slots)
    return slots, (False if any(s['status']=='wrong' for s in slots) else True if complete else None)

def load_benchmark():
    refs=[]
    with (BENCHMARK/'verified_pairs.csv').open(encoding='utf-8-sig',newline='') as f:
        for r in csv.DictReader(f):
            item=json.loads(r['expected_item_json'])
            refs.append({'id':r['reference_pair_id'],'paper_id':r['paper_id'],'included':r['reference_included']=='True',
                'comparison':json.loads(r['expected_comparison_json']), 'values':json.loads(r['reference_values_json']),
                'values_status':r['reference_values_status'],'values_label':r['values_label'],'label':r['label'],
                'basis':item.get('recall_basis','not_assessed'),'item':item,
                'invalid':(item.get('resolution') or {}).get('status')=='not_expected'})
    with (BENCHMARK/'verification_log.csv').open(encoding='utf-8-sig',newline='') as f:
        logs=[json.loads(r['item_json']) for r in csv.DictReader(f)]
    return refs,logs

def score_pairs(pairs,refs,invalid=(),baseline=None):
    matches={}; reverse=defaultdict(list); ambiguities=[]
    candidate_edges=defaultdict(list)
    allrefs={r['id']:r for r in refs}
    allrefs.update({r['id']:{**r,'included':False,'invalid':True} for r in invalid})
    graph,fields,pd,rd,contexts=alignment_graph(pairs,allrefs)
    match_details={}
    for rid,candidates in graph.items():
        for i in candidates:candidate_edges[i].append(rid)
    for ref in allrefs.values():
        candidates=graph[ref['id']]
        if len(candidates)==1 and len(candidate_edges[candidates[0]])==1:
            matches[ref['id']]=candidates[0];reverse[candidates[0]].append(ref)
            defects=[]
            if years(rd[ref['id']])[0]=='years' and years(pd[candidates[0]])[0]!='years':
                defects.append('year_missing_candidate')
            match_details[ref['id']]={'candidate_index':candidates[0],'pair_id':pairs[candidates[0]]['pair_id'],
                'field_defects':defects,'disambiguation_fields':fields[ref['id']]}
        elif candidates:
            ambiguities.append({'reference_id':ref['id'],'candidate_indices':candidates,
                                'competing_reference_ids':sorted({r for i in candidates for r in candidate_edges[i]})})
    precision_counts=Counter(); precision_rows=[]
    for i,p in enumerate(pairs):
        valid=[r for r in reverse[i] if r['included']]
        bad=[r for r in reverse[i] if r.get('invalid')]
        verdict='valid' if valid and not bad else 'invalid' if bad and not valid else 'unknown'
        precision_counts[verdict]+=1
        precision_rows.append({'pair_id':p['pair_id'],'verdict':verdict,'valid_reference_ids':[r['id'] for r in valid],
                               'invalid_reference_ids':[r['id'] for r in bad]})
    value_rows=[]; matched_value_rows=[]; correct={}; unsupported=[]
    for ref in refs:
        if ref.get('values_status')=='resolved':
            issues=[];reference_scalars(ref['values'],ref['comparison'],issues)
            if issues:unsupported.append({'reference_id':ref['id'],'issues':issues})
    assessed={}
    for ref in refs:
        if ref['id'] not in matches or not ref['included']: continue
        index=matches[ref['id']]
        if ref.get('values_status')!='resolved':
            correct[ref['id']]=False if match_details[ref['id']]['field_defects'] else None
            continue
        slots,ok=scalar_result(pairs[index],ref)
        correct[ref['id']]=False if match_details[ref['id']]['field_defects'] else ok
        matched_value_rows.extend({'candidate_index':index,'pair_id':pairs[index]['pair_id'],
            'reference_id':ref['id'],'values_label':ref.get('values_label'),**s} for s in slots)
        if ref.get('values_label') in ('model_2of2_unverified','spot_checked','rule_resolved'):
            assessed[index]=(ref,slots)
    # Step 2 population: exactly six slots per non-spurious candidate, including
    # every unresolved candidate. Confirmed both-missing slots are excluded only
    # after assessment. A candidate can never contribute twice.
    for i,p in enumerate(pairs):
        if precision_rows[i]['verdict']=='invalid':continue
        if i in assessed:
            ref,slots=assessed[i]
            value_rows.extend({'candidate_index':i,'pair_id':p['pair_id'],'reference_id':ref['id'],
                'values_label':ref.get('values_label'),**s} for s in slots)
        else:
            value_rows.extend({'candidate_index':i,'pair_id':p['pair_id'],'reference_id':None,
                'values_label':'not_assessed','field':k,'status':'unknown','actual':num(p.get(k)),
                'reference':None} for k in CORE)
    recall={}
    bases=['dual_checker_enumeration','single_checker_enumeration','not_assessed','mixed_reference','gpt','gemini']
    for basis in bases:
        if basis in ('gpt','gemini'):
            completed={r['paper_id'] for r in (baseline or {}).get('pair_recall',{}).get(basis,{}).get('per_paper',[])}
            selected=[r for r in refs if r['paper_id'] in completed and (r['item'].get('answers',{}).get(basis,{}) or {}).get('status') in ('matched','missed')]
            # Step 2 checker answers use captured / missed, with candidate verdict separate.
            if not selected:
                selected=[r for r in refs if r['paper_id'] in completed and (r['item'].get('answers',{}).get(basis,{}) or {}).get('status') not in ('not_expected','cannot_tell',None)]
            unknown=[]
        else:
            group=[r for r in refs if basis=='mixed_reference' or r['basis']==basis]
            selected=[r for r in group if r['included']]
            unknown=[r for r in group if not r['included'] and not r.get('invalid')]
        captured=sum(r['id'] in matches for r in selected)
        right=sum(correct.get(r['id']) is True for r in selected)
        correctness_unknown=sum(r['id'] in matches and correct.get(r['id']) is None for r in selected)
        correctly=metric(right,len(selected),len(unknown),basis+'; confirmed six-scalar correct / all expected comparisons')
        correctly['correctness_unassessed_within_denominator']=correctness_unknown
        correctly['upper']=(right+correctness_unknown+len(unknown))/(len(selected)+len(unknown)) if selected or unknown else None
        recall[basis]={'captured':metric(captured,len(selected),len(unknown),basis),
            'captured_correctly':correctly,
            'reference_ids':[r['id'] for r in selected], 'correctness_unassessed_captured':correctness_unknown}
    def core_metric(selected):
        return metric(sum(r['status']=='correct' for r in selected),sum(r['status'] in ('correct','wrong') for r in selected),
                      sum(r['status']=='unknown' for r in selected),'Step 2 candidate-level six-scalar population; unresolved slots included; confirmed spurious and both-missing excluded')
    # Unresolved matched references retain all six unknown slots in the matched
    # population. Single-checker value rows are shown separately, never promoted
    # into the confirmed Step 2 value-assessment basis.
    present={r['reference_id'] for r in matched_value_rows}
    for ref in refs:
        if ref['included'] and ref['id'] in matches and ref['id'] not in present:
            index=matches[ref['id']]
            matched_value_rows.extend({'candidate_index':index,'pair_id':pairs[index]['pair_id'],
                'reference_id':ref['id'],'values_label':'not_assessed','field':k,'status':'unknown',
                'actual':num(pairs[index].get(k)),'reference':None} for k in CORE)
    resolved=value_rows
    precision=metric(precision_counts['valid'],precision_counts['valid']+precision_counts['invalid'],precision_counts['unknown'],
                     'matched valid / assessed candidates; unmatched or contradictory identity is unknown')
    precision['counts']=dict(precision_counts)
    return {'precision':precision,'recall':recall,'core_values':core_metric(resolved),
            'matched_core_values':core_metric([r for r in value_rows if r['reference_id'] is not None]
                +[dict(r,status='unknown') for r in matched_value_rows
                  if r['candidate_index'] not in assessed]),
            'matched_core_values_all_resolved_bases':core_metric(matched_value_rows),
            'matched_core_values_by_basis':{label:core_metric([r for r in matched_value_rows if r['values_label']==label])
                for label in sorted({r['values_label'] for r in matched_value_rows})},
            'core_values_by_field':{k:core_metric([r for r in resolved if r['field']==k]) for k in CORE},
            'excluded_both_missing':sum(r['status']=='both_missing' for r in resolved),
            'precision_rows':precision_rows,'scalar_rows':value_rows,'alignment_ambiguities':ambiguities,
            'matches':matches,'match_details':match_details,'matched_scalar_rows':matched_value_rows,
            'field_defects':dict(Counter(code for row in match_details.values() for code in row['field_defects'])),
            'site_experiment_context':contexts,'candidate_count':len(pairs),
            'unsupported_reference_formats':unsupported}

def score_metadata(cores,registries,logs):
    oldpairs=[r['values'] for r in logs if r.get('kind')=='pair']
    oldarms={}; oldsites={}; oldcomparisons={}
    for p in oldpairs:
        pid=p['paper_id']
        for side in ('treatment','control'): oldarms[pid,p.get(side+'_arm_id')]=p.get(side+'_arm_label')
        if p.get('site_id') and p.get('site_name_reported'): oldsites[pid,p['site_id']]=p['site_name_reported']
        oldcomparisons[pid,p.get('comparison_id')]=(p.get('treatment_arm_label'),p.get('control_arm_label'))
    rows=[]
    for item in logs:
        if item.get('kind')!='metadata': continue
        pid=item['paper_id']; field=item['field']; entity=item['entity']; ref=item.get('resolution')
        status='unknown'; actual=None; candidates=[]
        core=cores.get(pid,{})
        if ref and entity=='treatment_arms':
            label=oldarms.get((pid,item.get('member_id')))
            if label:
                candidates=[a for a in core.get('treatment_arms',[]) if arms_match({'treatment_label':label},{'treatment_label':a['arm_label_reported']},'treatment_label')]
        elif ref and entity=='comparisons':
            labels=oldcomparisons.get((pid,item.get('member_id')))
            arms={a['arm_id']:a['arm_label_reported'] for a in core.get('treatment_arms',[])}
            if labels:
                candidates=[c for c in core.get('comparisons',[]) if all(arms_match({'treatment_label':labels[i]},
                    {'treatment_label':arms.get(c[k],'')},'treatment_label') for i,k in enumerate(('treatment_arm_id','control_arm_id')))]
        elif ref and entity=='site_registry':
            label=oldsites.get((pid,item.get('member_id')))
            candidates=[s for s in registries.get(pid,{}).get('sites',[]) if label and canon(s['site_name'])==canon(label)]
        # Metric and BD identities without source-aligned registry IDs are unknown, never matched by generated ID.
        if len(candidates)==1:
            record=candidates[0];actual=record.get('metadata',{}).get(field,record.get(field))
            status='correct' if same(actual,ref.get('value'),field) else 'wrong'
        rows.append({'paper_id':pid,'item_id':item['item_id'],'entity':entity,'field':field,'status':status,
                     'actual':actual,'reference':ref.get('value') if ref else None,'basis':item.get('label')})
    def measure(rr): return metric(sum(r['status']=='correct' for r in rr),sum(r['status'] in ('correct','wrong') for r in rr),sum(r['status']=='unknown' for r in rr),'resolved metadata with semantic entity alignment')
    return {'overall':measure(rows),'by_field':{f:measure([r for r in rows if r['field']==f]) for f in sorted({r['field'] for r in rows})},'rows':rows}

def run_score(run,output=None):
    run=Path(run);output=Path(output or run)
    pairs=[]; cores={}; registries={}; grid=[]; queue=[]; ledgers=[]
    for folder in sorted((run/'papers').glob('*')):
        if (folder/'pairs.json').exists(): pairs.extend(read(folder/'pairs.json'))
        if (folder/'core_tables.json').exists(): cores[folder.name]=read(folder/'core_tables.json')
        if (folder/'metadata_registry.json').exists(): registries[folder.name]=read(folder/'metadata_registry.json')
        if (folder/'grid_coverage.json').exists(): grid.extend(read(folder/'grid_coverage.json')['sources'])
        if (folder/'review_queue.json').exists(): queue.extend(read(folder/'review_queue.json'))
        if (folder/'ledger.json').exists(): ledgers.append(read(folder/'ledger.json'))
    refs,logs=load_benchmark(); baseline=read(STEP2/'tools/export/scores.json')
    invalid=[{'id':r['item_id'],'paper_id':r['paper_id'],'comparison':r['values']} for r in logs
             if r.get('kind')=='pair' and (r.get('resolution') or {}).get('status')=='spurious']
    score=score_pairs(pairs,refs,invalid,baseline)
    score['tier1']=score_metadata(cores,registries,logs)
    score['outcome_groups']={}
    def reference_group(r):
        d=descriptor(r['comparison'])
        if d['outcome_domain']=='Yield':return 'grain_yield'
        if d['outcome_domain']=='SOC' and d['carbon_pool'] not in ('bulk_soil','unclear','not_applicable'):return 'SOC_fractions_bound_C'
        if d['outcome_domain']=='SOC' and d['carbon_pool']=='bulk_soil':return 'bulk_SOC'
        return 'other'
    for name,predicate in [('grain_yield',lambda p:p.get('outcome_domain')=='Yield'),
        ('bulk_SOC',lambda p:p.get('outcome_domain')=='SOC' and p.get('carbon_pool')=='bulk_soil'),
        ('SOC_fractions_bound_C',lambda p:p.get('outcome_domain')=='SOC' and p.get('carbon_pool') not in ('bulk_soil','unclear','not_applicable'))]:
        selected=[p for p in pairs if predicate(p)]
        group=score_pairs(selected,[r for r in refs if reference_group(r)==name],invalid,baseline)
        score['outcome_groups'][name]={'candidate_count':len(selected),'precision':group['precision'],
            'reference_match_count':len(group['matches']),'core_values':group['core_values'],
            'recall':group['recall']['mixed_reference']}
    score.update(grid_coverage=metric(sum(s['extracted'] for s in grid),sum(s['expected'] for s in grid),basis='frozen included grids'),
        evidence_mode={'image_only_evidence_cells':sum(l.get('scope',{}).get('image_only_evidence_cells',0) for l in ledgers),
            'native_token_checkable_cells':sum(l.get('scope',{}).get('native_token_checkable',0) for l in ledgers),
            'image_only_evidence_pages':sum(l.get('scope',{}).get('image_only_evidence_pages',0) for l in ledgers),
            'image_only_evidence_sources':sum(l.get('scope',{}).get('image_only_evidence_sources',0) for l in ledgers),
            'image_only_evidence_source_regions':sum(l.get('scope',{}).get('image_only_evidence_source_regions',0) for l in ledgers),
            'source_scope_unchecked_regions':sum(l.get('scope',{}).get('source_scope_unchecked_regions',0) for l in ledgers),
            'basis':'completed paper ledgers; partial-paper observations not silently counted as checked'},
        grid_readable=metric(sum(s['readable'] for s in grid),sum(s['expected'] for s in grid),basis='readable cells, distinct from slots accounted for'),
        review_queue={'records':len(queue),'unique_cells':len({(r['paper_id'],r.get('cell_id')) for r in queue if r.get('cell_id')}),
                      'by_code':dict(Counter(r['code'] for r in queue))},
        completed_papers=sum(l['status']=='completed' for l in ledgers),failed_papers=sum(l['status']!='completed' for l in ledgers),selected_papers=30,observed_paper_ids=sorted(cores),candidate_pairs=len(pairs),
        cost_usd=sum(l['cost_usd'] for l in ledgers),provider_calls=sum(l['provider_calls'] for l in ledgers),
        mock_only=bool(ledgers) and all(l['provider_calls']==0 and l.get('mock_calls',0)>0 for l in ledgers),
        baseline_v5_11=baseline,**PROVISIONAL)
    write(output/'scores.json',score)
    def show(m):
        rate='NA' if m['rate'] is None else f"{m['rate']:.2%}"
        return f"{m['numerator']}/{m['denominator']} ({rate}); unassessed={m.get('not_assessed',0)}"
    text=['# Provisional Dev-30 pilot report','',
          'MOCK OFFLINE ENGINEERING RUN; these are not measured Terra accuracy results.' if score['mock_only'] else 'Development measurement only; no sealed release test.',
          '',f"Completed paper artifacts: {score['completed_papers']}/30; failed: {score['failed_papers']}. Candidate pairs: {len(pairs)}. Provider calls: {score['provider_calls']}; USD {score['cost_usd']:.6f}.",
          '', '## Recall by frozen reference basis','']
    for basis,rr in score['recall'].items():
        text += [f"{basis}: captured {show(rr['captured'])}; captured correctly {show(rr['captured_correctly'])}."]
        old=baseline['pair_recall'].get(basis,{})
        if old:
            text += [f"v5.11: captured {show(old.get('captured_metric',old))}." ]
    text += ['', '## Precision and core values','',f"v6 validity precision: {show(score['precision'])}; bounds {score['precision']['lower']} to {score['precision']['upper']}.",
        f"v5.11 jointly resolved validity precision: {show(baseline['pair_precision']['joint_resolved'])}.",
        f"v6 candidate-level six-scalar accuracy: {show(score['core_values'])}; bounds {score['core_values']['lower']} to {score['core_values']['upper']}.",
        f"v5.11 candidate-level six-scalar accuracy: {show(baseline['value_metrics']['core_value_accuracy'])}."]
    for field,m in score['core_values_by_field'].items(): text += [f"{field}: {show(m)}."]
    text += ['',f"Tier-1 accuracy: {show(score['tier1']['overall'])}. v5.11 agreement: {show(baseline['tier1_metadata']['two_of_two_agreement'])}; agreement and accuracy are different measures.",
        f"Real returned grid dispositions: {show(score['grid_coverage'])}; readable: {show(score['grid_readable'])}.",
        f"Image-only evidence: {score['evidence_mode']['image_only_evidence_cells']} cells and {score['evidence_mode']['image_only_evidence_pages']} pages; native-token-checkable cells: {score['evidence_mode']['native_token_checkable_cells']}. Image-only values have no native token/quote verification.",
        f"Image-only sources: {score['evidence_mode']['image_only_evidence_sources']}; source regions: {score['evidence_mode']['image_only_evidence_source_regions']}. Source-scope checks unavailable (page fallback): {score['evidence_mode']['source_scope_unchecked_regions']} regions.",
        f"Reference records with unsupported or absent scalar fields: {len(score['unsupported_reference_formats'])}; see reference IDs and reasons in scores.json.",
        f"Review queue: {len(queue)} records; {score['review_queue']['unique_cells']} distinct cells; by code {packed(score['review_queue']['by_code'])}.",
        '', '## Separate outcome groups','']
    for name,group in score['outcome_groups'].items(): text += [f"{name}: {group['candidate_count']} candidate pairs; recall {show(group['recall']['captured'])}; precision {show(group['precision'])}; core {show(group['core_values'])}."]
    text += ['', '## Provisional defaults','']+[v for v in PROVISIONAL['defaults'].values()]
    text += ['', '## Limitations','',
        'Frozen Step 2 references are model-based, incomplete and differ from provisional v6 scope. All unmatched pairs are unknown, never false positives. Bounds cover listed candidates/claims only, not unenumerated studies or shared model error.',
        'Captured-correctly means the six reference scalars agree where resolved; it is not a complete source-accuracy claim. The candidate-level accuracy bounds treat sole-checker scalar references as unassessed. Unsupported reference formats are listed by ID; ambiguous identities remain unassessed.',
        'Grid coverage includes every persisted frozen included grid, including failed/partial papers. Papers failing before a grid is frozen have no known cell denominator and are excluded from grid coverage.',
        'Generated arm or observation IDs are never accepted as identity evidence. Tier-1 metric/BD entities without semantic source bindings remain unassessed. Missing papers retain the full 30-paper benchmark denominator.',
        'v5.11 values shown are the original full-sample metrics; a two-paper mock run is not directly comparable. Mock responses demonstrate execution only.',
        'source_accuracy_verified=false; analysis_ready=false; provisional=true.','']
    textfile(output/'PILOT_REPORT.md','\n'.join(text))
    return score

def outcome_group(pair):
    d=descriptor(pair)
    if d['outcome_domain']=='Yield':return 'grain_yield'
    if d['outcome_domain']=='SOC':
        if d['carbon_pool']=='bulk_soil':return 'bulk_SOC'
        if d['carbon_pool'] not in UNKNOWN:return 'SOC_fractions_bound_C'
    return 'other'


def core_summary(rows,basis):
    return metric(sum(r['status']=='correct' for r in rows),sum(r['status'] in ('correct','wrong') for r in rows),
                  sum(r['status']=='unknown' for r in rows),basis)


def outcome_summaries(score,pairs,refs):
    """Slice the full mutual-uniqueness result; never rematch a subset."""
    result={}
    for name in ('grain_yield','bulk_SOC','SOC_fractions_bound_C'):
        indices={i for i,p in enumerate(pairs) if outcome_group(p)==name}
        rr=[r for r in refs if outcome_group(r['comparison'])==name]
        counts=Counter(score['precision_rows'][i]['verdict'] for i in indices)
        precision=metric(counts['valid'],counts['valid']+counts['invalid'],counts['unknown'],score['precision']['basis'])
        precision['counts']=dict(counts)
        expected=[r for r in rr if r['included']]
        unknown=[r for r in rr if not r['included'] and not r.get('invalid')]
        rids={r['id'] for r in rr}
        rows=[r for r in score['matched_scalar_rows'] if r['reference_id'] in rids]
        strict=[r if r['values_label'] in ('model_2of2_unverified','spot_checked','rule_resolved')
                else dict(r,status='unknown') for r in rows]
        result[name]={'candidate_count':len(indices),'precision':precision,
            'recall':metric(sum(r['id'] in score['matches'] for r in expected),len(expected),len(unknown),'mixed_reference'),
            'matched_core_values':core_summary(strict,'matched included pairs; dual/spot/rule value bases'),
            'matched_core_values_all_resolved_bases':core_summary(rows,'matched included pairs; includes single-checker values')}
    return result


def defect_profile(run,pairs,completed):
    from .legacy.flag_rules import load_registry
    registry,flags=load_registry()
    queues={};obs={}
    for pid in sorted(completed):
        folder=run/'papers'/pid
        queues[pid]=read(folder/'review_queue.json') if (folder/'review_queue.json').exists() else []
        obs[pid]={r['arm_observation_id']:r.get('cell_id') for r in read(folder/'core_tables.json')['observations']}
    rows=[];events=Counter();linked_events=set()
    for pid,queue in queues.items():events.update(q['code'] for q in queue)
    for p in pairs:
        pid=p['paper_id'];ids=set();sources=set()
        for side in ('treatment','control'):
            ids.add(p.get(side+'_observation_id'))
            ids.update(r['observation_id'] for r in p.get(side+'_repeated_measurements',[]))
            sources.update(r.get('source_id') for r in p.get(side+'_provenance',[]))
        cells={obs[pid].get(i) for i in ids}-{None,''}
        linked=[]
        for j,q in enumerate(queues[pid]):
            if (q.get('pair_id')==p['pair_id'] or (q.get('cell_id') and q['cell_id'] in cells)
                    or (not q.get('pair_id') and not q.get('cell_id') and q.get('source_id') and q['source_id'] in sources)):
                linked.append(q['code']);linked_events.add((pid,j))
        codes=set(p.get('flag_codes',[]))
        rows.append({'paper_id':pid,'pair_id':p['pair_id'],'linked_review_queue_codes':sorted(set(linked)),
            'linked_review_queue_record_count':len(linked),'queue_eligible_pair_flag_codes':sorted(c for c in codes if flags.get(c,{}).get('queue')),
            'flag_codes':sorted(codes),'mean_blockers':p.get('mean_blockers',[]),
            **{k:p.get(k) for k in registry['tiers']}})
    def frequencies(counter):
        return [{'code':c,'name':flags.get(c,{}).get('name',''),'pairs':n,'share':n/len(pairs) if pairs else None}
                for c,n in counter.most_common()]
    all_flags=Counter(c for r in rows for c in r['flag_codes'])
    return {'candidate_pairs':len(pairs),'tiers':{k:metric(sum(p.get(k) is True for p in pairs),len(pairs),basis='persisted pair flag tier; not source accuracy') for k in registry['tiers']},
        'review_queue_records':sum(events.values()),'review_queue_records_per_pair':sum(events.values())/len(pairs) if pairs else None,
        'review_queue_by_code':dict(events.most_common()),'review_queue_linked_records':len(linked_events),
        'review_queue_unlinked_records':sum(events.values())-len(linked_events),
        'linked_review_queue_codes_per_pair':frequencies(Counter(c for r in rows for c in r['linked_review_queue_codes'])),
        'queue_eligible_pair_flags':frequencies(Counter(c for r in rows for c in r['queue_eligible_pair_flag_codes'])),
        'blocking_flags':frequencies(Counter({c:n for c,n in all_flags.items() if flags.get(c,{}).get('blocks','none')!='none' or c=='R06'})),
        'mean_blockers':frequencies(Counter(c for r in rows for c in r['mean_blockers'])),
        'basis':'Completed papers only; queue events linked by explicit pair ID, cell or source provenance, once per pair/code. Paper-wide unbound events are not assigned to every pair. Persisted flags/tiers are descriptive, not validated scientific defects.',
        'per_pair':rows}


def audit_samples(output,pairs,refs,invalid,score,seed=20261130):
    from difflib import SequenceMatcher
    allrefs={r['id']:r for r in refs}
    allrefs.update({r['id']:{**r,'included':False,'invalid':True} for r in invalid})
    graph,fields,pd,rd,_=alignment_graph(pairs,allrefs)
    rng=random.Random(seed)
    def sample(population,n):return rng.sample(sorted(population),min(n,len(population)))
    def bundle(rid,index):
        r=allrefs[rid];p=pairs[index] if index is not None else None
        return {'reference_id':rid,'paper_id':r['paper_id'],'reference_included':r.get('included',False),
            'reference_invalid':r.get('invalid',False),'reference_basis':r.get('basis'),
            'reference_values_status':r.get('values_status'),'reference_values_label':r.get('values_label'),
            'reference_comparison':r['comparison'],'reference_descriptor':rd[rid],'reference_values':r.get('values'),
            'candidate_index':index,'candidate':p,'candidate_descriptor':pd[index] if p is not None else None,
            'field_defects':score['match_details'].get(rid,{}).get('field_defects',[])}
    matches=[bundle(rid,score['matches'][rid]) for rid in sample(score['matches'],30)]
    for row in matches:
        ref=allrefs[row['reference_id']]
        row['six_scalar_comparison']=scalar_result(row['candidate'],ref)[0] if ref.get('values_status')=='resolved' else None
    unmatched=[]
    for rid in sample([r['id'] for r in refs if r['included'] and r['id'] not in score['matches']],30):
        candidates=[i for i,p in enumerate(pairs) if p['paper_id']==allrefs[rid]['paper_id']]
        b=rd[rid]
        def distance(i):
            a=pd[i]
            differences=[a['outcome_metric']!=b['outcome_metric'],years(a)!=years(b),depth_cm(a['depth'])!=depth_cm(b['depth']),
                canon(a['aggregation_basis'])!=canon(b['aggregation_basis']),
                not arms_match(a,b,'treatment_label'),not arms_match(a,b,'control_label'),
                bool(crop_name(a['crop']) and crop_name(b['crop']) and crop_name(a['crop'])!=crop_name(b['crop'])),
                a['carbon_pool']!=b['carbon_pool'],a['carbon_pool_label']!=b['carbon_pool_label']]
            similarity=sum(SequenceMatcher(None,canon(a[k]),canon(b[k])).ratio() for k in
                           ('treatment_label','control_label','year_or_season','depth','measurement_basis','carbon_pool_label'))
            return (a['outcome_domain']!=b['outcome_domain'],sum(differences),-similarity,i)
        index=min(candidates,key=distance) if candidates else None
        row=bundle(rid,index)
        blocker=first_blocking_rule(pd[index],b,fields[rid]) if index is not None else 'no_candidate_in_paper'
        row.update(first_blocking_rule=blocker or 'mutual_uniqueness',compatible_candidate_indices=graph[rid],
                   nearest_distance=list(distance(index)) if index is not None else None)
        unmatched.append(row)
    matched_indices=set(score['matches'].values())
    candidate_sample=[{'candidate_index':i,'candidate':pairs[i],'descriptor':pd[i],
        'compatible_reference_ids':[rid for rid,indices in graph.items() if i in indices],
        'verdict':score['precision_rows'][i]['verdict']} for i in sample([i for i in range(len(pairs)) if i not in matched_indices],20)]
    outputs={'matches_30.json':matches,'unmatched_included_references_30.json':unmatched,
             'unmatched_candidates_20.json':candidate_sample}
    for name,rows in outputs.items():
        write(output/name,{'seed':seed,'matcher':MATCHER_VERSION,'rows':rows})
    textfile(output/'README.md',
        '# SCORE2 audit samples\n\nSeed: 20261130. Sorted populations, local Python random.Random sampling, no replacement.\n\n'
        'matches_30.json samples all mutual-unique matches, including invalid/unknown references where present; inclusion and validity are explicit. '
        'unmatched_included_references_30.json samples included references in the same completed 20 papers. '
        'Nearest candidates are chosen in the same paper, preferring the same domain, then fewer descriptor differences, then greater text similarity, then stable candidate index. '
        'Values never rank or select identities. The first blocking rule is from the actual shared matcher; compatible but non-unique edges are labelled mutual_uniqueness.\n\n'
        'unmatched_candidates_20.json samples unmatched v6 candidates. Full candidate rows retain source locations and values for coordinator review.\n')
    return {name:str(output/name) for name in outputs}


def show_metric(m):
    return f"{m['numerator']}/{m['denominator']} ({m['rate']:.2%})" if m['rate'] is not None else f"{m['numerator']}/{m['denominator']} (NA)"


def render_score2_report(result,output):
    def table_row(label,s):
        p=s['precision'];c=s['matched_core_values'];r=s['recall']['mixed_reference']['captured']
        bound='NA' if p['lower'] is None else f"{p['lower']:.2%} to {p['upper']:.2%}"
        return f"| {label} | {s['candidate_count']} | {show_metric(r)} | {show_metric(p)} | {p['counts'].get('unknown',0)}; {bound} | {show_metric(c)}; unknown slots {c['not_assessed']} |"
    lines=['# SCORE2: shared-matcher Dev-30 comparison','',
        'Offline rescore, zero provider calls and zero new spend. Frozen plan SHA256 verified. Development evidence only; source_accuracy_verified=false; analysis_ready=false.',
        '', '## Headline: the same 20 completed papers','',
        '| System | Candidates | Matched/captured recall | Validity precision, assessed | Unknown candidates; precision bounds | Six-scalar accuracy, matched pairs |',
        '|---|---:|---|---|---|---|',table_row('v5.11',result['v5_11_same20']),table_row('v6',result['v6_same20']),
        '', 'Captured recall uses included mixed-reference comparisons. Validity precision treats matches to invalid references as invalid; unmatched or ambiguous candidates stay unknown. Bounds assign every unknown candidate invalid or valid, respectively. They are identification bounds, not confidence intervals.',
        '', 'Six-scalar headline accuracy uses the same Step 2 dual/spot/rule assessment bases for both systems. Numerator is correct numeric slots; denominator is correct plus wrong slots. Confirmed both-missing slots are excluded. Unresolved or sole-checker slots remain unknown in this headline. The expanded table below also exposes all resolved reference-value bases, including single-checker values. Missing candidate years are field defects and prevent captured-correctly credit; they do not change the six scalar values.',
        '', '## v5.11 on all 30 papers','',
        '| System | Candidates | Matched/captured recall | Validity precision, assessed | Unknown candidates; precision bounds | Six-scalar accuracy, matched pairs |',
        '|---|---:|---|---|---|---|',table_row('v5.11 all 30',result['v5_11_all30']),
        '', '## Expanded scalar evidence and reference bases','',
        '| System/population | Six scalars, all resolved value bases | Unknown slots | Both-missing slots |',
        '|---|---|---:|---:|']
    for name in ('v5_11_same20','v6_same20','v5_11_all30'):
        s=result[name];m=s['matched_core_values_all_resolved_bases']
        lines.append(f"| {name} | {show_metric(m)} | {m['not_assessed']} | {sum(r['status']=='both_missing' for r in s['matched_scalar_rows'])} |")
    lines+=['','| System/population | Recall basis | Captured | Correctly captured, including field defects |','|---|---|---|---|']
    for name in ('v5_11_same20','v6_same20','v5_11_all30'):
        for basis,rr in result[name]['recall'].items():
            lines.append(f"| {name} | {basis} | {show_metric(rr['captured'])} | {show_metric(rr['captured_correctly'])} |")
    lines+=['','## Outcome groups','',
        '| Population | System | Outcome group | Candidates | Recall | Precision | Unknown candidates; bounds | Matched six scalars: headline / all resolved bases |',
        '|---|---|---|---:|---|---|---|---|']
    for name,population,system in [('v5_11_same20','Same 20','v5.11'),('v6_same20','Same 20','v6'),('v5_11_all30','All 30','v5.11')]:
        for group,g in result[name]['outcome_groups'].items():
            p=g['precision'];bounds='NA' if p['lower'] is None else f"{p['lower']:.2%} to {p['upper']:.2%}"
            lines.append(f"| {population} | {system} | {group} | {g['candidate_count']} | {show_metric(g['recall'])} | {show_metric(p)} | {p['counts'].get('unknown',0)}; {bounds} | {show_metric(g['matched_core_values'])} / {show_metric(g['matched_core_values_all_resolved_bases'])} |")
    profile=result['defect_profile']
    lines+=['','Groups slice the full alignment result; they never rematch after removing competing references. Candidate groups follow candidate descriptors; recall and matched scalar groups follow reference descriptors.',
        '', '## Descriptive v6 defect profile','',profile['basis'],'',
        f"Review queue: {profile['review_queue_records']} records, {profile['review_queue_records_per_pair']:.3f} records per candidate pair; {profile['review_queue_linked_records']} explicitly linked events and {profile['review_queue_unlinked_records']} unlinked events."]
    for key,m in profile['tiers'].items():lines.append(f"{key}: {show_metric(m)}.")
    lines+=['','| Code | Queue-eligible flag on pairs | Explicitly linked queue code on pairs |','|---|---:|---:|']
    linked={r['code']:r for r in profile['linked_review_queue_codes_per_pair']}
    flags={r['code']:r for r in profile['queue_eligible_pair_flags']}
    for code in sorted(set(linked)|set(flags)):
        lines.append(f"| {code} | {flags.get(code,{}).get('pairs',0)} | {linked.get(code,{}).get('pairs',0)} |")
    lines+=['','Most frequent blocking flags: '+', '.join(f"{r['code']} {r['name']} {r['pairs']}/{profile['candidate_pairs']} ({r['share']:.1%})" for r in profile['blocking_flags'][:10])+'.',
        '', '## Audit samples','']
    lines.extend(f"{name}: `{path}`" for name,path in result['audit_samples'].items())
    lines+=['', '## Matcher and value-assessment details','',
        'Site/experiment labels use generic-word removal and token containment only for disambiguation. A single named site/experiment and empty sides never block. Ambiguous many-to-one and one-to-many edges remain unknown. Crop comparisons require one resolved target crop on each side. Arms preserve abbreviation and sign constraints. Explicit scientific basis conflicts remain blockers. Missing candidate years require mutual uniqueness and are recorded as defects.',
        'Specific fraction identities remain conservative: differing non-bulk pool classes or explicit fraction labels block. Bulk-soil descriptive labels do not block. Fractions are never silently collapsed into bulk SOC.',
        'Candidate and reference means/SDs convert once from their own declared units to common target units. No values, generated IDs or source page matches are used to choose comparison identities.',
        f"Missing-candidate-year defects: v5.11 same 20 {result['v5_11_same20']['field_defects']}; v6 same 20 {result['v6_same20']['field_defects']}; v5.11 all 30 {result['v5_11_all30']['field_defects']}.",
        '', '## Tests','',result.get('tests','Pending full suite; see score2_audit/test_results.txt after execution.'),
        '', '## Problems and limits','']
    lines.extend(result['problems'])
    lines+=['',f"Input integrity: {result.get('input_integrity','pending final hash verification')}.",
        'Old scores.json and PILOT_REPORT.md are retained. Full per-pair verdicts, scalar rows, bases, ambiguity edges, and match defects are in scores_v2.json.','']
    textfile(output/'PILOT_REPORT_v2.md','\n'.join(lines))


def run_score2(run,output=None):
    run=Path(run);output=Path(output or run);audit=output/'score2_audit'
    completed=set(read(run/'run_result.json')['completed'])
    pipeline_map=read(STEP2/'final_pipeline_map.json')
    all_ids={r['paper_id'] for r in pipeline_map['papers']}
    if len(completed)!=20 or len(all_ids)!=30 or not completed<=all_ids:
        raise ValueError('SCORE2 population contradicts the frozen 20/30 contract')
    v6=[p for pid in sorted(completed) for p in read(run/'papers'/pid/'pairs.json')]
    v5=[];source_files=[]
    for row in sorted(pipeline_map['papers'],key=lambda r:r['paper_id']):
        path=Path(row['final_run_folder'])/'papers'/row['paper_id']/'pairs.json'
        if path.resolve()!=Path(row['pairs']['path']).resolve():raise ValueError('Step 2 pairs path contradicts final run folder')
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        if digest!=row['pairs']['sha256']:raise ValueError('Step 2 pairs hash changed: '+row['paper_id'])
        records=read(path)
        if any(p['paper_id']!=row['paper_id'] for p in records):raise ValueError('Step 2 paper identity mismatch')
        v5.extend(records);source_files.append({'path':str(path),'sha256':digest})
    refs,logs=load_benchmark();baseline=read(STEP2/'tools/export/scores.json')
    invalid=[{'id':r['item_id'],'paper_id':r['paper_id'],'comparison':r['values']} for r in logs
        if r.get('kind')=='pair' and (r.get('resolution') or {}).get('status')=='spurious']
    result={'matcher':MATCHER_VERSION,'matcher_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'provider_calls':0,'new_spend_usd':0,'completed_paper_ids':sorted(completed),'all_paper_ids':sorted(all_ids),
        'step2_pair_sources':source_files,**PROVISIONAL}
    populations=[('v5_11_same20',[p for p in v5 if p['paper_id'] in completed],completed),
        ('v6_same20',v6,completed),('v5_11_all30',v5,all_ids),('v6_all30',v6,all_ids)]
    for name,pairs,pids in populations:
        rr=[r for r in refs if r['paper_id'] in pids]
        score=score_pairs(pairs,rr,[r for r in invalid if r['paper_id'] in pids],baseline)
        score['outcome_groups']=outcome_summaries(score,pairs,rr)
        score['candidate_order']=[{'paper_id':p['paper_id'],'pair_id':p['pair_id']} for p in pairs]
        result[name]=score
    profile=defect_profile(run,v6,completed)
    write(audit/'defect_profile_per_pair.json',profile)
    result['defect_profile']={k:v for k,v in profile.items() if k!='per_pair'}
    result['audit_samples']=audit_samples(audit,v6,[r for r in refs if r['paper_id'] in completed],
        [r for r in invalid if r['paper_id'] in completed],result['v6_same20'])
    result['problems']=[
        'Frozen references are incomplete and model-based; agreement with them is not source verification.',
        'The paid pilot completed only 20/30 papers; same-20 results describe completers, not all-paper pipeline success.',
        'Sparse dual/spot/rule scalar evidence limits headline accuracy; single-checker values are disclosed separately.',
        'Matched-pair scalar accuracy is conditional on different matched subsets, not a paired value comparison.',
        'Unknown candidates are not false positives; precision bounds do not cover unenumerated comparisons or shared model error.',
        'Specific fraction-label conflicts and remaining year/arm/timepoint ambiguity remain unresolved under the authorized matcher.',
        'Review queues include unbound paper/source issues; per-pair profiles use explicit provenance links and persisted flags only.']
    write(output/'scores_v2.json',result)
    render_score2_report(result,output)
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--run',type=Path,default=RUN);parser.add_argument('--out',type=Path)
    parser.add_argument('--score2',action='store_true',help='Shared matcher comparison, preserving original score files')
    args=parser.parse_args()
    if args.score2:
        score=run_score2(args.run,args.out)
        print(packed({'completed_papers':len(score['completed_paper_ids']),'candidate_pairs':score['v6_same20']['candidate_count'],
            'new_spend_usd':0,'report':str((args.out or args.run)/'PILOT_REPORT_v2.md')}))
        return
    score=run_score(args.run,args.out)
    print(packed({'completed_papers':score['completed_papers'],'candidate_pairs':score['candidate_pairs'],'provider_calls':score['provider_calls'],'report':str((args.out or args.run)/'PILOT_REPORT.md')}))

if __name__=='__main__': main()
