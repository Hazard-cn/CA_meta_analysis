from pathlib import Path
import json,csv,re,collections,itertools,sys
from decimal import Decimal,InvalidOperation
ROOT=Path(__file__).resolve().parent

def csvrows(folder,name):
 p=folder/(name+'.csv')
 return list(csv.DictReader(p.open(encoding='utf-8-sig',newline=''))) if p.exists() else []
def clean(x):return str(x).replace('−','-').replace('–','-').replace('—','-').strip()
def crop(x):return {'pea':'peas','field pea':'peas','spring wheat':'wheat','oilseed rape':'canola','rapeseed':'canola'}.get(str(x).lower(),str(x).lower())
def num(x):
 try:return Decimal(clean(x))
 except (InvalidOperation,ValueError):return None

def arm_tuple(r):
 label=r['arm_label_reported']
 till=r['tillage_category'] if r['tillage_category'] in ('CT','NT') else next((x for x in ['CT','NT'] if re.search(r'\b'+x+r'\b',label)),None)
 straw='NS' if re.search(r'\bNS\b|straw removed',label,re.I) else 'S' if re.search(r'\bS\b|straw retained',label,re.I) else ('NS' if r.get('residue_management')=='removed' else 'S' if 'retained' in r.get('residue_management','') else None)
 match=re.search(r'(\d+)\s*(?:kg\s*)?N',label)
 if not match:match=re.search(r'\bN\s*=?\s*(\d+)',label)
 if not match:match=re.search(r'^\s*(\d+)',r.get('n_fertilizer_reported',''))
 return (till,straw,int(match.group(1)) if match else None)
ALL=set(itertools.product(('CT','NT'),('NS','S'),(0,40,80,120)))
def expected_members(g):
 t=g['table'];ctx=g['row_context'];col=g['column_context'];nset={0,120} if t=='Table 6' else {0,40,80,120}
 members={a for a in ALL if a[2] in nset}
 token=col if t in ('Table 1','Table 3','Table 4') else ctx
 parts=token.split('|')
 if len(parts)==3:
  a,b,n=parts;return {x for x in members if (a=='ALL' or x[0]==a) and (b=='ALL' or x[1]==b) and x[2]==int(n)}
 if len(parts)==2:return {x for x in members if x[0]==parts[0] and x[1]==parts[1]}
 if token in ('CT','NT'):return {x for x in members if x[0]==token}
 if token in ('NS','S'):return {x for x in members if x[1]==token}
 if re.fullmatch(r'N\d+',token):return {x for x in members if x[2]==int(token[1:])}
 raise ValueError((t,ctx,col))
def member_key(s):return tuple(sorted(s,key=str))
def goldkey(g):
 year=g.get('year','') if g['table']!='Table 5' else ''
 # Deep mineral-N sampling is not described consistently by the source methods.
 # Do not turn a conservative unknown time into a script error in this audit.
 if g['table']=='Table 4' and g['outcome'] in ('NO3','NH4') and g.get('depth_cm') in ('15-30','30-60'):year=''
 return (g['table'],year,g['outcome'],g.get('depth_cm',''),member_key(expected_members(g)))
def part_of(text):
 return next((s for s in ('seed','straw','chaff','root') if re.search(r'\b'+s+r's?\b',text.lower())),None)
def kind4(text):
 t=text.lower()
 for name,patterns in [('NO3',['no3','nitrate']),('NH4',['nh4','ammonium']),('LFOM',['lfom','light fraction organic matter']),('LFOC',['lfoc','light fraction organic c','light fraction carbon']),('LFN',['lfn','light fraction n','light fraction nitrogen']),('TOC',['toc','total organic c','soc stock','soil organic carbon stock']),('TN',['tn','total n','total nitrogen'])]:
  if any(re.search(r'\b'+re.escape(p)+r'\b',t) for p in patterns):return name
 return None

def source_key(r,members):
 table=r['table_figure_id'];name=r['outcome_name_reported'];ctx=r['row_context'];col=clean(r['column_context']);year=r['measurement_year'];depth=''
 if table in ('Table 1','Table 2'):
  part=part_of(name) or part_of(ctx+' '+col)
  outcome=part+'_yield' if part and part!='root' else 'root_mass' if part else None
 elif table=='Table 3':
  text=name;part=part_of(name) or part_of(ctx);element='N' if re.search(r'\bN\b|nitrogen',text,re.I) else 'C' if re.search(r'\bC\b|carbon',text,re.I) else None
  if not element:element='N' if re.search(r'\bN\b|nitrogen',ctx,re.I) else 'C' if re.search(r'\bC\b|carbon',ctx,re.I) else None
  outcome=part+('_N_uptake' if element=='N' else '_C_removal') if part and element else None
 elif table=='Table 4':
  outcome=kind4(name+' '+ctx)
  depth=clean(r['soil_depth_top_cm'])+'-'+clean(r['soil_depth_bottom_cm'])
  if outcome in ('NO3','NH4') and depth in ('15-30','30-60'):year=''
 elif table=='Table 5':
  year='';depth='0-5'
  if 'MWD' in col.upper() or 'mwd' in name.lower() or 'diameter' in name.lower():outcome='MWD'
  else:
   rg=re.search(r'(?:[<>]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?)',col)
   if not rg:rg=re.search(r'(?:[<>]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?)',clean(name))
   outcome='aggregate_fraction_'+rg.group(0).replace(' ','') if rg else None
 elif table=='Table 6':outcome='N2O_N_cumulative'
 else:return None
 return(table,year,outcome,depth,member_key(members))

def normalize_unit(u):
 u=clean(u).replace('⁻','-').replace('¹','1').replace(' ','').replace('^','').replace('−','-')
 u=u.replace('ha-1','/ha').replace('kg-1','/kg').replace('g-1','/g')
 return u

def equivalent_units(g,r):
 got=normalize_unit(r['unit_reported']);expected=normalize_unit(g['unit'])
 accepted={expected}
 if g['table']=='Table 3':accepted.add('kg/ha') # Table 3 header denotes N/C in outcome definition.
 return got in accepted

def evaluate(folder,label):
 folder=Path(folder);gold=json.loads((ROOT/'source_gold_tables.json').read_text())['rows']
 arms=csvrows(folder,'treatment_arms');at={r['arm_id']:arm_tuple(r) for r in arms}
 scopes={r['scope_id']:r for r in csvrows(folder,'arm_scopes')};ev={r['arm_observation_id']:r for r in csvrows(folder,'observation_evidence')}
 ao=csvrows(folder,'arm_observations');table_rows=[r for r in ao if r['table_figure_id'] in {f'Table {i}' for i in range(1,7)} and r['data_location_type']=='table']
 mapped=collections.defaultdict(list);unparsed=[]
 for r in table_rows:
  try:
   if r['arm_id'] in at:members={at[r['arm_id']]}
   else:members={at[a] for a in json.loads(scopes[r['arm_id']]['member_arm_ids'])}
   key=source_key(r,members)
   # Canonicalize purely numeric aggregate bin spellings.
   if key and key[2] and key[2].startswith('aggregate_fraction_'):
    suffix=key[2].removeprefix('aggregate_fraction_')
    for g in gold:
     if g['table']=='Table 5' and g['outcome'].startswith('aggregate_fraction_'):
      gs=g['outcome'].removeprefix('aggregate_fraction_')
      if re.sub(r'\.0(?=\D|$)','',suffix)==re.sub(r'\.0(?=\D|$)','',gs):key=(key[0],key[1],g['outcome'],key[3],key[4]);break
   mapped[key].append(r)
  except Exception as e:unparsed.append({'record':r,'reason':str(e)})
 records=[];used=set();fields=collections.Counter();passedfields=collections.Counter()
 for g in gold:
  matches=mapped.get(goldkey(g),[]);problems=[];r=matches[0] if len(matches)==1 else None
  if not matches:problems.append({'field':'record','expected':'source-bound core observation','actual':'missing or semantic key mismatch'})
  elif len(matches)>1:problems.append({'field':'record','expected':'one matching core observation','actual':f'{len(matches)} duplicates'})
  checks={}
  if r:
   used.add(r['arm_observation_id']);e=ev.get(r['arm_observation_id'],{})
   checks['mean_value']=num(r['mean_value'])==num(g['value_raw'])
   checks['unit_reported']=equivalent_units(g,r)
   checks['source_page']=r['source_pdf_page']==str(g['page'])
   checks['n']=r['n']=='4' if g['scope']=='arm_mean' else not r['n']
   checks['uncertainty']=not r['uncertainty_value'] and not r['sd_derived'] and r['uncertainty_type'] in ('none','not_reported','')
   checks['statistic_level']=e.get('statistic_level') in ('interaction_cell','arm_mean','treatment_mean') if g['scope']=='arm_mean' else e.get('statistic_level')==g['scope']
   if 'crop' in g:checks['crop']=crop(r['crop_name'])==g['crop']
   if g['table']=='Table 6':
    start,end=g['time_window'].split('/');checks['time_window']=r['measurement_start_date']==start and r['measurement_end_date']==end
    checks['cumulative_not_annual']=r['outcome_metric'] in ('seasonal_cumulative','cumulative') and 'annual' not in r['unit_reported'].lower()
   if g['table'] in ('Table 1','Table 2','Table 3') and 'root' in g['outcome']:
    checks['root_depth']=num(r['soil_depth_top_cm'])==0 and num(r['soil_depth_bottom_cm'])==15
   if g['table']=='Table 5':checks['soil_depth']=num(r['soil_depth_top_cm'])==0 and num(r['soil_depth_bottom_cm'])==5
   if g['outcome']=='TOC':checks['SOC_stock_definition']=r['outcome_metric']=='stock' and r['outcome_name_standard']=='soc_stock'
   if g['outcome']=='seed_yield':checks['actual_seed_yield']=part_of(r['outcome_name_reported'])=='seed' and r['outcome_metric'] in ('yield','amount') and not any(x in r['outcome_name_reported'].lower() for x in ('equivalent','revenue'))
   for field,ok in checks.items():
    fields[field]+=1;passedfields[field]+=int(ok)
    if not ok:problems.append({'field':field,'expected':'see source gold and methods pp2-3','actual':r.get(field,dict(r)) if field not in ('mean_value','unit_reported') else r[field]})
  records.append({'gold_id':g['gold_id'],'source_locator':g['source_locator'],'core_priority':g['core_priority'],'gold':g,'observation_id':r['arm_observation_id'] if r else None,'matched':bool(r),'correct':bool(r) and not problems,'numeric_correct':checks.get('mean_value',False),'problems':problems})
 unexpected=[r for r in table_rows if r['arm_observation_id'] not in used]
 result={'label':label,'folder':str(folder),'source_gold_rows':len(gold),'table_records_extracted':len(table_rows),'all_core_rows':len(ao),'matched':sum(r['matched'] for r in records),'correct':sum(r['correct'] for r in records),'numeric_correct':sum(r['numeric_correct'] for r in records),'priority_expected':sum(g['core_priority'] for g in gold),'priority_matched':sum(r['matched'] for r in records if r['core_priority']),'priority_correct':sum(r['correct'] for r in records if r['core_priority']),'unexpected_table_rows':unexpected,'parser_unresolved':unparsed,'field_counts':dict(fields),'field_correct_counts':dict(passedfields),'source_conflicts_excluded':True,'actual_arm_count':len(arms),'actual_arm_combinations_correct':set(at.values())==ALL,'rows':records}
 (ROOT/f'{label}_quality.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
 print({k:v for k,v in result.items() if k not in ('rows','unexpected_table_rows','parser_unresolved')})
 print('unexpected',len(unexpected),'parser unresolved',len(unparsed))
 if any(r['problems'] for r in records):print('problem fields',collections.Counter(p['field'] for r in records for p in r['problems']))
 return result
if __name__=='__main__':evaluate(sys.argv[1],sys.argv[2])
