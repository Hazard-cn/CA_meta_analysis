"""Targeted v2.8.1 regression cases. Synthetic evidence is never source approval."""
import csv,json,re,sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from repair_contracts import validate_baselines, unknown_uncertainty_bridge, validate_nonmean, relation_unit_evidence
from numeric_contract import parse_printed_number,validate_conversion_contract
from formula_contract import formula_family
from scope_contract import _BASIS_SIGNALS

def put(p,name,rows): (p/name).write_text(json.dumps({'version':'1','records':rows}),encoding='utf8')
def baseline(tmp_path,value='',disposition='retain_source_only',rawunit='kg P ha-1'):
 r=dict(experiment_id='E',field='baseline_available_p_value',raw_value='13',raw_unit=rawunit,normalized_value=value,conversion_factor='1',timing='before_treatment',depth_basis='0–15 cm',disposition=disposition,reason='area amount not concentration',source_pdf_page='2',source_locator='Methods',source_quote='13 kg ha-1 Olsen-P',evidence_image='page.png',review_status='reviewed',reviewer='synthetic')
 put(tmp_path,'baseline_source_evidence.json',[r]); e=[];b=[]
 validate_baselines(tmp_path,{'experiments':[{'experiment_id':'E','baseline_available_p_value':value}]},{'release_version':'2.8.1'},e,b,lambda *a:True)
 return e,b

def test_s01_area_amount_rejected(tmp_path): assert any('area amount' in x for x in baseline(tmp_path,'13','core')[0])
def test_s01_source_only_preserved(tmp_path): assert baseline(tmp_path)==([],[])
def test_s01_no_bare_legacy_approval(tmp_path):
 e=[];b=[];validate_baselines(tmp_path,{'experiments':[{'experiment_id':'E','baseline_ph':'8.6'}]},{'release_version':'2.8.1'},e,b,lambda *a:True);assert b and not e

def test_s02_aux_missing_core_flagged(tmp_path):
 with (tmp_path/'context_table_text_values.csv').open('w',newline='') as f:
  w=csv.DictWriter(f,fieldnames=['side_id','category','column','value_raw']);w.writeheader();w.writerow(dict(side_id='X1',category='baseline',column='OC',value_raw='.285'))
 e=[];b=[];validate_baselines(tmp_path,{'experiments':[{'experiment_id':'E'}]},{},e,b,lambda *a:True);assert any('X1' in x for x in b)

def test_s02_post_treatment_not_baseline(tmp_path):
 (tmp_path/'context_table_text_values.csv').write_text('side_id,category,column,value_raw\nX1,post_treatment,OC,.285\n')
 e=[];b=[];validate_baselines(tmp_path,{'experiments':[]},{},e,b,lambda *a:True);assert not e and not b

@pytest.mark.parametrize('name',['Agronomic N use efficiency','N use efficiency','Nitrogen use efficiency'])
def test_s03_nue_alias(name): assert formula_family({'outcome_name_reported':name})=='NUE'
def test_s03_not_phosphorus(): assert formula_family({'outcome_name_reported':'Phosphorus use efficiency'}) is None

def test_s04_unknown_bridge_keeps_blank(): assert unknown_uncertainty_bridge({},dict(uncertainty_capture='unavailable',uncertainty_type='unclear'))
@pytest.mark.parametrize('core,pos',[({'sd_derived':'1'},dict(uncertainty_type='unclear')),({},dict(uncertainty_type='SD')),({'uncertainty_type':'none'},dict(uncertainty_type='unclear'))])
def test_s04_no_sd_or_none_waiver(core,pos): assert not unknown_uncertainty_bridge(core,dict(uncertainty_capture='unavailable',**pos))

def test_s05_nonmean_rejects_mean_binding(tmp_path):
 e=[];b=[];validate_nonmean(tmp_path,{'result_id':'R','result_type':'plotted_coordinate','arm_observation_id':'AO'},e,b,lambda *a:True);assert e

def test_s05_coordinate_pair(tmp_path):
 rows=[]
 for axis,value in [('x','2'),('y','3')]:
  rows.append(dict(result_id=axis,result_type='plotted_coordinate',source_locator='Fig1',evidence_image='p.png',source_value_raw='digitized',unit='g/kg',review_status='reviewed',reviewer='synthetic',payload={'axis':axis,'value':value,'marker_id':'M1','paired_result_id':'y' if axis=='x' else 'x'}))
 put(tmp_path,'nonmean_source_evidence.json',rows)
 def check():
  e=[];b=[];validate_nonmean(tmp_path,dict(result_id='x',result_type='plotted_coordinate',source_locator='Fig1',evidence_image='p.png',value_raw='digitized',unit_reported='g/kg',value_reported='2'),e,b,lambda *a:True);return e,b
 assert check()==([],[])
 rows[1]['payload']['marker_id']='M2';put(tmp_path,'nonmean_source_evidence.json',rows);assert check()[0]

def test_s06_relation_evidence_scoped(tmp_path):
 entry=dict(table='source_result_relations',field='value_scale_factor',record_id='Q',normalized_value='1',reported_value='1',definition='1 kg m-3 = 1 kg grain m-3 water',source_pdf_page='11;12',source_locator='text',evidence_image='p11.png',reference_evidence_image='p12.png',source_quote='same crop and irrigation productivity',reference_source_locator='Table9',review_status='reviewed',reviewer='synthetic',result_id='R2',reference_result_id='R1',from_unit='kg m-3',to_unit='kg grain m-3 water')
 put(tmp_path,'result_relation_unit_evidence.json',[entry]);e=[]
 rows=relation_unit_evidence(tmp_path,{'relation_id':'Q'},{'result_id':'R1','unit_reported':'kg m-3','evidence_image':'p12.png'},{'result_id':'R2','unit_reported':'kg grain m-3 water','evidence_image':'p11.png'},e,lambda *a:True)
 assert not e and rows
 assert not validate_conversion_contract(entry['from_unit'],entry['to_unit'],'1',rows,'Q',evidence_table='source_result_relations',evidence_field='value_scale_factor')['blockers']
 assert validate_conversion_contract(entry['from_unit'],entry['to_unit'],'1',rows,'WRONG',evidence_table='source_result_relations',evidence_field='value_scale_factor')['blockers']
 assert validate_conversion_contract('kg ha-1','t ha-1','1',rows,'Q',evidence_table='source_result_relations',evidence_field='value_scale_factor')['errors']

def test_s07_baseline_phrase():
 assert re.search(_BASIS_SIGNALS['baseline'],'Before start of the experiment',re.I)
 assert not re.search(_BASIS_SIGNALS['baseline'],'before harvesting the treated crop',re.I)

def test_s07_year_suffix():
 p=Path(__file__).resolve().parents[1]/'scripts'/'scope_contract.py'
 text=p.read_text(encoding='utf8');assert r'\b(?:19|20)[0-9]{2}[a-z]?\b' in text
 assert re.search(r'\b(?:19|20)[0-9]{2}[a-z]?\b','Singh et al., 2010b')
 assert not re.search(r'\b(?:19|20)[0-9]{2}[a-z]?\b','2010foo')

@pytest.mark.parametrize('raw,unit,value,approx',[('∼154','person days ha-1','154',True),('about US $1532','US$ ha-1','1532',True),('∼$304','USD ha-1','304',True),('US$ 10','US$','10',False)])
def test_s08_currency_approx(raw,unit,value,approx):
 p=parse_printed_number(raw,unit);assert p['status']=='parsed' and str(p['mean'])==value and p['approximate']==approx
@pytest.mark.parametrize('raw,unit',[('US$ 10','EUR'),('net loss US$165','US$'),('US$10–20','US$'),('<US$10','US$'),('∼10–20','kg')])
def test_s08_never_parse_range_or_prose(raw,unit): assert parse_printed_number(raw,unit)['status']=='unresolved'


@pytest.mark.parametrize('kind,payload,scalar',[
 ('range',{'lower':'1','upper':'3'},''),
 ('interquartile_range',{'value':'2','lower_probability':'0.25','upper_probability':'0.75','population':'four year plots'},'2'),
 ('probability',{'value':'0.6','event':'profit above threshold','population':'plots'},'0.6'),
 ('exceedance_quantile',{'value':'620','exceedance_probability':'0.6','population':'plots'},'620')])
def test_s05_distribution_is_not_mean(tmp_path,kind,payload,scalar):
 row=dict(result_id='R',result_type=kind,source_locator='Fig',evidence_image='p.png',source_value_raw='original expression',unit='1' if kind=='probability' else 'original unit',review_status='reviewed',reviewer='synthetic',payload=payload)
 put(tmp_path,'nonmean_source_evidence.json',[row]);e=[];b=[]
 validate_nonmean(tmp_path,dict(result_id='R',result_type=kind,source_locator='Fig',evidence_image='p.png',value_raw='original expression',unit_reported='1' if kind=='probability' else 'original unit',value_reported=scalar),e,b,lambda *a:True)
 assert not e and not b


def test_s05_percent_probability_preserves_printed_scale(tmp_path):
 r=dict(result_id='P',result_type='probability',source_locator='text',evidence_image='p.png',source_value_raw='95%',unit='%',review_status='reviewed',reviewer='synthetic',payload={'value':'95','event':'profit above 1000','population':'farms'})
 put(tmp_path,'nonmean_source_evidence.json',[r]);e=[];b=[]
 validate_nonmean(tmp_path,dict(result_id='P',result_type='probability',source_locator='text',evidence_image='p.png',value_raw='95%',unit_reported='%',value_reported='95'),e,b,lambda *a:True)
 assert not e and not b
