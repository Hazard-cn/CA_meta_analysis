"""Generate scientific NT/RT versus CT contrasts, never numerical inversion."""
import copy
from itertools import combinations
from .rescope_article import label_states, tillage, residue, boolean, norm, known, extra_value
from .legacy.derived_fields import annual_n
from .util import digest

BACKGROUND=('n_fertilizer_kg_ha','mineral_pk_applied','organic_amendment_type','organic_amendment_mg_ha',
            'irrigation_regime','warming_delta_c','crop_establishment_method')

def arm_states(arm):
    meta=arm.get('metadata') or {};management=arm.get('management') or {}
    label=label_states(arm.get('arm_label_reported',''));conflicts=[]
    out={}
    for field,key,convert in (('tillage_category','tillage',tillage),('residue_management','RR',residue),('rotation_temporal','CR',boolean)):
        values={convert(v) for v in (meta.get(field),arm.get(field))}-{None}
        inferred=label[{'RR':'residue','CR':'rotation'}.get(key,key)]
        if len(values)>1 or (values and inferred and inferred not in values):conflicts.append(field)
        out[key]=next(iter(values)) if len(values)==1 else inferred if not values else None
    out['background']={k:meta.get(k) if known(meta.get(k)) else management.get(k) for k in BACKGROUND}
    out['background']['crop_establishment_method']=extra_value('crop_establishment_method',out['background']['crop_establishment_method'])
    if not known(out['background']['n_fertilizer_kg_ha']):out['background']['n_fertilizer_kg_ha']=annual_n(meta)
    out['weed']=meta.get('weed_control_method') or management.get('weed_control_method')
    out['conflicts']=conflicts
    out['factor_aggregation']='marginal_mean' if arm.get('arm_estimand_type')=='marginal_mean' else 'factorial_cell'
    return out

def weed_substitution(a,b):
    x,y=norm(a),norm(b)
    chemical=lambda s:any(t in s for t in ('herbicide','chemical','glyphosate'))
    mechanical=lambda s:any(t in s for t in ('tillage','mechanical','cultivation','plough','plow'))
    return chemical(x) and mechanical(y) or mechanical(x) and chemical(y)

def classify(t,c,evidence):
    a,b=arm_states(t),arm_states(c);unknown=[];differences=[];rules=[]
    conflicts=a['conflicts']+b['conflicts']
    for field in BACKGROUND:
        x,y=a['background'][field],b['background'][field]
        if known(x) and known(y):
            if norm(x)!=norm(y):differences.append(field)
        else:unknown.append(field)
    if known(a['weed']) and known(b['weed']) and norm(a['weed'])!=norm(b['weed']):
        if weed_substitution(a['weed'],b['weed']):rules.append('R08_weed_substitution')
        else:differences.append('weed_control_method')
    states={k:'unknown' if not a[k] or not b[k] else 'same' if a[k]==b[k] else 'differs' for k in ('RR','CR')}
    balances={norm((e.get('metadata') or {}).get('cointerventions_balanced',e.get('cointerventions_balanced'))) for e in evidence}
    balances-={'','none','unclear','not reported','unknown'}
    if len(balances)>1:conflicts.append('cointerventions_balanced')
    changed=[k for k,v in states.items() if v=='differs']
    other=[]
    for e in evidence:
        for raw in (e.get('other_differences'),(e.get('metadata') or {}).get('other_differences')):
            if raw:other.extend(raw if isinstance(raw,list) else [raw])
    modeled={'rr':'RR','residue':'RR','residue management':'RR','residue_management':'RR',
             'cr':'CR','rotation':'CR','crop rotation':'CR','rotation_temporal':'CR'}
    residual=[v for v in other if not (modeled.get(norm(v)) in changed or (norm(v) in ('weed','weed control','weed_control','weed_control_method') and 'R08_weed_substitution' in rules))]
    differences.extend('reported_other_difference:'+str(v) for v in residual)
    negative=bool(balances & {'no','false','partly'})
    # A negative balance cannot be overridden by equality in three selected
    # fields. Its only narrow exception has an exhaustive modeled explanation.
    explained=bool(other) and not residual and bool(changed or 'R08_weed_substitution' in rules)
    allowed_balance=not negative or explained
    common=allowed_balance and not residual and (any(e.get('common_management_explicitly_reported') is True for e in evidence) or bool(balances & {'yes','true'}))
    # Equality of N, water and weed management is positive background evidence.
    equal=lambda k:known(a['background'][k]) and known(b['background'][k]) and norm(a['background'][k])==norm(b['background'][k])
    common |= allowed_balance and not residual and equal('n_fertilizer_kg_ha') and equal('irrigation_regime') and known(a['weed']) and known(b['weed']) and (norm(a['weed'])==norm(b['weed']) or bool(rules))
    if negative and not explained:unknown.append('explicit_unbalanced_cointerventions')
    unknown+= [k for k,v in states.items() if v=='unknown']
    cls='conflict_management' if conflicts else 'out_confounded_management' if differences else 'unclear_management'
    if not conflicts and not differences and common and all(v!='unknown' for v in states.values()):
        cls='in_broad_joint' if changed else 'in_strict'
    sub='overall_only'
    if a['RR'] in ('retained','removed') and a['CR'] in ('yes','no'):
        sub=('+' if a['RR']=='retained' else '-')+'RR'+('+' if a['CR']=='yes' else '-')+'CR'
    return {'comparison_class':cls,'figure1_subcategory':sub,'components_changed':changed,
            'management_differences':differences,'management_unknown_fields':sorted(set(unknown)),
            'management_conflict_fields':sorted(set(conflicts)),'management_states':{'treatment':a,'control':b},
            'common_management_evidence':common,'rule_codes':rules,'management_evidence':copy.deepcopy(evidence)}

def generate_comparisons(inv):
    """Old comparison records supply evidence only, never candidate enumeration."""
    arms=inv.get('treatment_arms',[]);prior=inv.get('comparisons',[]);out=[];excluded=[]
    for a,b in combinations(arms,2):
        if a.get('experiment_id')!=b.get('experiment_id'):continue
        aa,bb=arm_states(a),arm_states(b);reason=None
        if any(x.get('reference_plot') or x.get('arm_estimand_type')=='natural_reference' for x in (a,b)):reason='out_reference_or_crop'
        elif aa['tillage']==bb['tillage'] and aa['tillage']:reason='out_same_tillage'
        elif {aa['tillage'],bb['tillage']}=={'NT','RT'}:reason='out_nt_vs_rt'
        elif not ({aa['tillage'],bb['tillage']} & {'NT','RT'} and 'CT' in (aa['tillage'],bb['tillage'])):reason='unclear_tillage'
        elif aa['factor_aggregation']!=bb['factor_aggregation'] or sorted(a.get('marginal_over_factors') or [])!=sorted(b.get('marginal_over_factors') or []):reason='out_factor_aggregation_mismatch'
        elif 'tillage' in (a.get('marginal_over_factors') or []):reason='out_same_tillage'
        if reason:
            excluded.append({'arm_ids':[a['arm_id'],b['arm_id']],'rule_code':reason});continue
        t,c=(a,b) if aa['tillage'] in ('NT','RT') else (b,a)
        ev=[e for e in prior if {e.get('treatment_arm_id'),e.get('control_arm_id')}=={a['arm_id'],b['arm_id']}]
        for e in ev:
            if e.get('treatment_arm_id')==c['arm_id']:
                excluded.append({'legacy_comparison_id':e.get('comparison_id'),'rule_code':'unclear_reversed_direction','numerically_inverted':False})
        result=classify(t,c,ev)
        comp={'comparison_id':'det:'+digest([t['experiment_id'],t['arm_id'],c['arm_id']])[:20],
              'experiment_id':t['experiment_id'],'treatment_arm_id':t['arm_id'],'control_arm_id':c['arm_id'],
              'contrast_type':'joint_intervention' if result['components_changed'] else 'tillage_only',
              'metadata':{'cointerventions_balanced':'yes' if result['common_management_evidence'] else 'unclear'},
              'source_evidence_located':bool(ev),'core_evidence_located':bool(ev),'generated_deterministically':True,**result}
        if result['comparison_class']=='out_confounded_management':
            excluded.append({**comp,'rule_code':'out_confounded_management'});continue
        if result['comparison_class'] in ('unclear_management','conflict_management'):
            comp.update(flag_codes=['R08','R17'],flag_reasons={'R17':['Management missing/conflicting: '+','.join(result['management_unknown_fields']+result['management_conflict_fields'])]})
        out.append(comp)
    return out,excluded
