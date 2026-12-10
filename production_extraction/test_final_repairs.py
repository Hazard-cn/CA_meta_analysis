import unittest,tempfile,json,copy
from pathlib import Path
from unittest.mock import patch
from semantics import normalize_row
from evidence_rules import apply_subgroups
from gate import deduplicate,mean_issues
from provenance import single_match,bind_provenance,adjacent_page_match
from table_context import printed_table_binding
from text_pipeline import normalize_independent_design,inventory_with_recovery,OutputTruncated,INV
from transport_deepseek import DeepSeekClient,ProviderError,make_payload

class FinalRepairs(unittest.TestCase):
    def row(self,**kw):
        return dict(outcome_domain='SOC',unit_reported='g/kg',outcome_name_reported='soil organic carbon',quality_flags=[],**kw)
    def test_N03_negative_moisture(self):
        inv={'treatment_arms':[],'comparisons':[]}
        for phrase in ('not adjusted for moisture content','unadjusted grain yield','without moisture adjustment','no moisture adjustment'):
            r=normalize_row(dict(outcome_domain='Yield',unit_reported='t/ha',outcome_name_reported=phrase,quality_flags=[]),inv)
            self.assertEqual(r['yield_basis'],'raw_grain_moisture_unadjusted');self.assertEqual(r['outcome_metric'],'grain_yield')
        inv['measurement_basis_rules']=[dict(basis_rule_id='rule',outcome_domain='Yield',basis_type='grain_moisture_adjusted',description='grain yield not adjusted for moisture',provenance=[])]
        r=normalize_row(dict(outcome_domain='Yield',unit_reported='t/ha',outcome_name_reported='grain yield',quality_flags=[]),inv)
        self.assertEqual(r['yield_basis'],'raw_grain_moisture_unadjusted')
    def test_N04_units_and_fraction_preservation_idempotent(self):
        ids=[]
        for fraction in ('external particulate organic matter','internal particulate organic matter'):
            r=apply_subgroups(dict(x_label=fraction+' >50 µm',stratum_label_reported='surface layer',subgroup_context=fraction))
            self.assertEqual(r['stratum_dimensions']['aggregate_size_um'],'>50')
            self.assertNotIn('aggregate_size_mm',r['stratum_dimensions']);self.assertIn(fraction,r['stratum_label_reported']);self.assertIn('surface layer',r['stratum_label_reported'])
            self.assertEqual(apply_subgroups(copy.deepcopy(r)),r);ids.append(r['stratum_id'])
        self.assertEqual(len(set(ids)),2)
        r=apply_subgroups(dict(x_label='>2 mm',stratum_label_reported='fraction A',column_context='0-5 cm'))
        self.assertEqual(r['stratum_dimensions']['aggregate_size_mm'],'>2');self.assertIn('fraction A',r['stratum_label_reported'])
        r=apply_subgroups(dict(x_label='0-5 cm',stratum_label_reported='organic component B'))
        self.assertIn('organic component B',r['stratum_label_reported']);self.assertIn('depth_cm=0-5',r['stratum_label_reported'])
        r=apply_subgroups(dict(x_label='>50',panel_locator='aggregate SOC'))
        self.assertNotIn('aggregate_size_mm',r['stratum_dimensions'])
    def test_N04_aggregate_mass_not_soil(self):
        for u in ('mg C/g aggregate','mg C g−1 aggregate','g/kg aggregate'):
            r=normalize_row(dict(outcome_domain='SOC',unit_reported=u,measurement_basis='soil_mass',quality_flags=[]),{'treatment_arms':[]})
            self.assertEqual(r['measurement_basis'],'aggregate_mass')
    def test_N02_interaction_enters_key(self):
        from gate import identity
        base=dict(stratum_label_reported='slope upper',interaction_factors=[dict(factor='irrigation',level='level one')])
        a=apply_subgroups(copy.deepcopy(base));b=apply_subgroups({**base,'interaction_factors':[dict(factor='irrigation',level='level two')]})
        self.assertNotEqual(identity(a,False),identity(b,False));self.assertIn('irrigation',a['stratum_label_reported'])
    def test_N02_unrepresented_factor_rejected(self):
        from text_pipeline import validate_table_row
        inv={'treatment_arms':[{'arm_id':'a','arm_label_reported':'Disc'}]}
        t={'width':2,'rows':[{'row_index':2,'role':'data','cells':['Disc Wet','3.2']}],'caption':'Yield: interactions between tillage and irrigation','column_header_paths':['Sub treatments','Yield']}
        r=dict(source_row_index=2,source_column_index=2,mean_value=3.2,arm_id='a',experiment_id='e',interaction_factors=[],is_marginal_mean=False)
        with self.assertRaisesRegex(ValueError,'Interaction row label'):validate_table_row(r,inv,t)
    def test_N05_inputs_not_storage(self):
        for label in ('total water entry','cumulative infiltration','water intake','irrigation inflow'):
            r=normalize_row(dict(outcome_domain='SWC',outcome_name_reported=label,unit_reported='mm',quality_flags=[]),{'treatment_arms':[]})
            self.assertFalse(r['target_outcome_eligible'])
        r=normalize_row(dict(outcome_domain='SWC',outcome_name_reported='soil water storage',unit_reported='mm',is_change_score=False),{'treatment_arms':[]})
        self.assertEqual(r['outcome_metric'],'soil_water_storage');self.assertIsNot(r.get('target_outcome_eligible'),False)
    def test_F02_any_core_anchor_unmatched_core_warns(self):
        b={'pdf_sha256':'hash','sources':[dict(source_id='s',physical_page=1,kind='native_pdf_text',text='A randomized complete block design had three field replications.') ]}
        r=dict(design_type='randomized_complete_block',provenance=[dict(source_id='s',quote='A randomized complete block design had three field replications.'),dict(source_id='s',quote='A split plot design continued across a floating table.')])
        bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertFalse(r['source_evidence_located'])
        r['provenance']=r['provenance'][1:];bind_provenance(r,b);self.assertFalse(r['core_evidence_located'])
    def test_F02_cross_page_floating_box_excluded(self):
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'p.pdf';d=fitz.open();p=d.new_page(width=600,height=800);p.insert_text((40,740),'The randomized experiment had three replications')
            p=d.new_page(width=600,height=800);p.insert_text((40,100),'Table 2. Floating content 52 48');p.insert_text((40,300),'for each management treatment in separate plots.');d.save(path);d.close()
            b=dict(pdf_path=str(path),pdf_sha256='hash',assets=[dict(kind='table',physical_page=2,source_bbox_points=[30,80,550,230])])
            q='The randomized experiment had three replications for each management treatment in separate plots.'
            self.assertIsNotNone(adjacent_page_match(q,b,1));self.assertIsNone(adjacent_page_match(q.replace('three','five'),b,1))
    def test_F03_period_not_decimal_continuation(self):
        self.assertTrue(single_match('32.1 mg C g−1 soil','32.1 mg C g\x021 soil')[0])
        self.assertTrue(single_match('47.4 Mg SOC ha−1','47.4 Mg SOC ha\x021. Next sentence')[0])
        self.assertTrue(single_match('mean 4.00','mean 4.00.')[0])
        for wrong,source in [('mean 4.00','mean 4.001'),('mean 4','mean 4.1'),('mean 4.00','mean -4.00'),('mean 4.00','mean 14.00')]:self.assertFalse(single_match(wrong,source)[0])
    def test_F02_all_located_design_not_reset_by_keyword_list(self):
        b={'pdf_sha256':'hash','sources':[dict(source_id='s',physical_page=1,kind='native_pdf_text',text='Fourteen management systems were studied. The surface area of each plot is 40 m by 50 m.')]}
        r=dict(design_type='factorial',provenance=[dict(source_id='s',quote='Fourteen management systems were studied.'),dict(source_id='s',quote='The surface area of each plot is 40 m by 50 m.')])
        bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertTrue(r['source_evidence_located'])
    def test_F02_short_arm_cell_unique_local_table(self):
        b=dict(pdf_sha256='hash',sources=[dict(source_id='p',physical_page=3,kind='native_pdf_text',text='A body label followed by values'),dict(source_id='t',physical_page=3,kind='archived_v190_table',text='<table><tr><td>Q Z</td><td>7.2</td></tr></table>')])
        r=dict(arm_id='a',provenance=[dict(source_id='p',quote='Q Z')]);bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertEqual(r['provenance'][0]['source_id'],'t')
        r=dict(arm_id='a',provenance=[dict(source_id='p',quote='Q Y')]);bind_provenance(r,b);self.assertFalse(r['core_evidence_located'])
        r=dict(mean_value=7.2,provenance=[dict(source_id='p',quote='7.2')]);bind_provenance(r,b);self.assertFalse(r['core_evidence_located'])
        b['sources'].append({**b['sources'][1],'source_id':'second'})
        r=dict(arm_id='a',provenance=[dict(source_id='p',quote='Q Z')]);bind_provenance(r,b);self.assertFalse(r['core_evidence_located'])
    def test_F05_wrapped_caption_and_font_mapping(self):
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'p.pdf';d=fitz.open();p=d.new_page();p.insert_text((40,100),'Table 3')
            p=d.new_page();p.insert_text((40,80),'Results are shown in Table 4.');p.insert_text((40,140),'Table I')
            p=d.new_page();p.insert_text((40,100),'Table 5')
            p=d.new_page();p.insert_text((40,80),'Table');p.insert_text((40,96),'12');d.save(path);d.close()
            b=dict(pdf_path=str(path),pdf_sha256='hash',sources=[])
            a=dict(physical_page=2,source_bbox_points=[40,160,500,400]);r=printed_table_binding(b,a)
            self.assertEqual(r['table_figure_id'],'Table 4');self.assertTrue(r['font_mapping_correction'])
            a=dict(physical_page=4,source_bbox_points=[40,120,500,400]);self.assertEqual(printed_table_binding(b,a)['table_figure_id'],'Table 12')
    def duplicate_row(self,kind,id,time,depth=None):
        return dict(arm_observation_id=id,data_location_type=kind,experiment_id='e',arm_id='a',outcome_domain='SOC',outcome_metric='stock',measurement_year='2003',measurement_basis='soil_area',is_marginal_mean=False,unit_reported='Mg/ha',mean_value=55.,uncertainty_value=2.2,uncertainty_type='SD',timepoint_within_year=time,soil_depth_top_cm=0 if depth else None,soil_depth_bottom_cm=depth,core_evidence_located=True,provenance=[dict(quote='55.0 ± 2.2',quote_match=True)])
    def test_F06_month_containment_and_single_depth(self):
        body=self.duplicate_row('text','body','April 2003');table=self.duplicate_row('table','table','April',20)
        table['stratum_label_reported']='0-20 cm'
        rows,dup=deduplicate([body,table]);self.assertEqual(len(rows),1);self.assertEqual(rows[0]['duplicate_observation_ids'],['body'])
        precise={**body,'soil_depth_top_cm':0.0,'soil_depth_bottom_cm':20.0,'crop_name':'cereal/legume rotation'}
        self.assertEqual(len(deduplicate([precise,{**table,'crop_name':'cereal/legume'}])[0]),1)
        for change in ({'timepoint_within_year':'May'},{'measurement_year':'2004'},{'mean_value':56.},{'stratum_label_reported':'fraction B'},{'soil_depth_bottom_cm':10}):
            self.assertEqual(len(deduplicate([{**body,**change},table])[0]),2)
        other={**table,'arm_observation_id':'other','soil_depth_bottom_cm':10,'stratum_label_reported':'0-10 cm'}
        self.assertEqual(len(deduplicate([body,table,other])[0]),3)
        self.assertEqual(len(deduplicate([{**body,'timepoint_within_year':'April 1'},{**table,'timepoint_within_year':'April 2'}])[0]),2)
    def test_U01_rcbd_not_paired_but_explicit_pair_preserved(self):
        d=dict(paper={'study_design_class':'field_experiment'},experiments=[dict(experiment_id='e',design_type='randomized_complete_block',provenance=[dict(quote='Three independent field plots, ordinary Student t-test.')])],comparisons=[dict(experiment_id='e',paired_design=True,provenance=[])])
        normalize_independent_design(d);self.assertFalse(d['comparisons'][0]['paired_design'])
        d['comparisons'][0].update(paired_design=True,provenance=[dict(quote='Paired plots were analysed with a paired t-test.')]);normalize_independent_design(d);self.assertTrue(d['comparisons'][0]['paired_design'])
    def test_D01_partial_content_preserved_and_per_call_config_immutable(self):
        import sys
        from common import ds_client
        config={'provider':dict(endpoint='https://api.deepseek.com/chat/completions',model='deepseek-flash',reasoning_effort='high',thinking={'type':'enabled'},max_tokens=32768,timeout_seconds=10)}
        c=DeepSeekClient(config,api_key='synthetic-test-key');partial=' {"paper": "unfinished\\n'
        class Response:
            status_code=200
            def json(self):return {'id':'response-test','model':'deepseek-flash','usage':{'prompt_tokens':10,'completion_tokens':20},'choices':[{'finish_reason':'length','message':{'content':partial}}]}
        receipts=[]
        with patch.object(c,'session') as ss:
            ss.return_value.post.return_value=Response()
            with self.assertRaises(ProviderError) as e:c.complete('system','payload',{'reasoning_effort':'low'},receipts.append)
            self.assertEqual(e.exception.content,partial);self.assertEqual(receipts[0]['content'],partial)
            self.assertEqual(ss.return_value.post.call_args.kwargs['json']['reasoning_effort'],'low')
        self.assertEqual(config['provider']['reasoning_effort'],'high');self.assertIn('request_completed_utc',e.exception.audit)
    def test_N01_truncation_degrades_to_disjoint_stages(self):
        calls=[]
        def fake(client,pid,phase,prompt,payload,schema,check=None,request_options=None):
            calls.append((phase,schema,request_options))
            if phase=='inventory':raise OutputTruncated('length')
            return {k:[] for k in schema['properties']}
        with patch('text_pipeline.call',fake),patch('text_pipeline.inv_check'),patch('text_pipeline.jsonschema.validate'),patch('text_pipeline.save'):
            inventory_with_recovery(None,'synthetic',{},'prompt',{})
        self.assertEqual(len(calls),3);self.assertEqual(calls[0][2]['reasoning_effort'],'low')
        self.assertEqual(calls[1][2]['thinking'],{'type':'disabled'})
        a=set(calls[1][1]['properties']);b=set(calls[2][1]['properties']);self.assertFalse(a&b)
        self.assertEqual(a|b,set(INV['properties'])|{'additional_treatment_arms','additional_comparisons'})
        self.assertEqual(calls[2][1]['properties']['additional_treatment_arms'],INV['properties']['treatment_arms'])
    def test_D01_response_json_has_verbatim_partial(self):
        from common import ds_call
        class Client:
            def complete(self,*args,**kwargs):
                audit=dict(usage={'prompt_tokens':5,'completion_tokens':5},finish_reason='length',request_started_utc='2026-01-04T00:00:00+00:00',request_completed_utc='2026-01-04T00:00:01+00:00')
                raise ProviderError('truncated',audit,'  {"partial":\n')
        class Ledger:
            def records(self):return []
            def reserve_many(self,items,dispatch_at=None):pass
            def authorize_dispatch(self,*args,**kwargs):pass
            def settle(self,*args):pass
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'run_policy.json').write_text(json.dumps(dict(prefer_offpeak=False,wave_id='test')))
            with patch('common.OUT',root),patch('common.Budget',Ledger):r=ds_call(Client(),'paper','inventory','system',{})
            saved=json.loads(next(root.rglob('response.json')).read_text(encoding='utf8'))
            self.assertEqual(saved['content'],'  {"partial":\n');self.assertEqual(saved['audit']['finish_reason'],'length')

if __name__=='__main__':unittest.main()
