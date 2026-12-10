"""Collect actionable local contract errors once, before any model repair."""
from v32_common import fingerprint
from shared_materialize import check_source_evidence, validate_plan_fields, plan_field_sets

PROTECTED = {'mean_value','value_raw','n','uncertainty_value','sd_derived','arm_id',
             'arm_observation_id','paper_id','experiment_id','source_pdf_page'}

def inspect_plan(folder, plan):
    problems=[]
    try:
        validate_plan_fields(plan)
    except Exception as exc:
        problems.append({'path':'/','kind':'field_schema','message':str(exc)[:12000]})
    for table,fields,path in plan_field_sets(plan):
        if table=='arm_observations' and isinstance(fields,dict):
            for key in sorted(set(fields)&PROTECTED):
                problems.append({'path':path+'/'+key,'kind':'protected_observation_field',
                    'value':fields[key],'message':'Use supported source-cell / independent-n interface; no direct override'})
    checked={}
    def walk(value,path=''):
        if isinstance(value,dict):
            if {'page','quote','locator'}<=set(value):
                signature=fingerprint({k:value[k] for k in ('page','quote','locator','exact_quote','external_source','body_source','evidence_set') if k in value})
                if signature not in checked:
                    try:
                        check_source_evidence(folder,value);checked[signature]=None
                    except Exception as exc:
                        checked[signature]=str(exc)
                if checked[signature]:
                    problems.append({'path':path,'kind':'source_evidence','page':value['page'],
                                     'quote':value['quote'],'message':checked[signature]})
            for key,item in value.items():
                walk(item,path+'/'+str(key).replace('~','~0').replace('/','~1'))
        elif isinstance(value,list):
            for i,item in enumerate(value):walk(item,path+'/'+str(i))
    walk(plan)
    return {'problems':problems,'unique_evidence_checks':len(checked),
            'model_calls':0,'scientific_accuracy_certified':False}
