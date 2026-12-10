import unittest,tempfile,copy
from pathlib import Path
from provenance import canonical,single_match,bind_provenance
from gate import deduplicate,mean_issues,sd_value
from semantics import normalize_row
from text_pipeline import validate_management_periods
from table_context import printed_table_binding
from vision_batch import expand_plan,PLAN
from vision_standard import plan_with_fallback

class Engineering(unittest.TestCase):
    def test_atomic_replace_retries_reader_lock(self):
        from unittest.mock import patch
        from common import save,read
        import os
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'receipt.json';real=os.replace;count=[0]
            def replace(a,b):
                count[0]+=1
                if count[0]<3:raise PermissionError('reader holds destination')
                return real(a,b)
            with patch('common.os.replace',replace),patch('common.time.sleep'):
                save(path,{'value':1})
            self.assertEqual(read(path),{'value':1});self.assertEqual(count[0],3)
    def test_cache_repeated_arm_labels_require_rotation(self):
        from vision_cache import map_arms
        a={'arm_id':'a','arm_label_reported':'CT','tillage_category':'conventional_inversion','management':{'crop_sequence':['barley']}}
        b={**a,'arm_id':'b','management':{'crop_sequence':['barley','fallow']}}
        self.assertEqual(map_arms([a,b],[b,a]),{'a':'a','b':'b'})
        with self.assertRaises(ValueError):map_arms([a,b],[a,{**a,'arm_id':'c'}])
    def test_F01_measurement_period(self):
        d={'experiments':[{'experiment_id':'e','sampling_events':[{'year':2008,'event_type':'sampling'}]}],'treatment_arms':[{'experiment_id':'e','management':{'residue_action':'not_reported'},'historical_management_legacy':[{'action':'burned','start_year':None,'end_year':2003}]}]}
        validate_management_periods(d)
        d['treatment_arms'][0]['management']['residue_action']='burned'
        with self.assertRaises(ValueError):validate_management_periods(d)
    def test_F02_primary_cell_not_paraphrased_note(self):
        b={'pdf_sha256':'hash','sources':[{'source_id':'t','kind':'archived_v190_table_row','physical_page':1,'text':'CT | 4.9 ± 0.3'}]}
        r={'mean_value':4.9,'provenance':[{'source_id':'t','quote':'4.9 ± 0.3','location':'table cell'},{'source_id':'t','quote':'Invented note about standard errors','location':'footnote'}]}
        bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertFalse(r['source_evidence_located'])
        r['provenance']=r['provenance'][1:];bind_provenance(r,b);self.assertFalse(r['core_evidence_located'])
    def test_F02_background_vs_design(self):
        b={'pdf_sha256':'hash','sources':[{'source_id':'m','kind':'native_pdf_text','physical_page':1,'text':'Three replicate plots were randomized.'}]}
        r={'design_type':'randomized_complete_block','provenance':[{'source_id':'m','quote':'Three replicate plots were randomized.','location':'Methods'},{'source_id':'m','quote':'A field trial on Entisol at the experimental station.','location':'background'}]}
        bind_provenance(r,b);self.assertTrue(r['core_evidence_located'])
        r['provenance'][1]['quote']='Five plots were randomized.';bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertFalse(r['source_evidence_located'])
    def test_F02_exact_quote_crosses_page_header(self):
        import fitz
        from provenance import adjacent_page_match
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'pages.pdf';d=fitz.open();a=d.new_page(width=600,height=800);a.insert_text((40,740),'The randomized experiment had three replications')
            a=d.new_page(width=600,height=800);a.insert_text((40,40),'Journal 22 (2007) 54-63');a.insert_text((40,80),'for reduced tillage and four for conventional tillage.');d.save(path);d.close()
            b={'pdf_path':str(path),'pdf_sha256':'hash'};quote='The randomized experiment had three replications for reduced tillage and four for conventional tillage.'
            self.assertEqual(adjacent_page_match(quote,b,1)['physical_pages'],[1,2])
            self.assertIsNone(adjacent_page_match(quote.replace('three','six'),b,1))
    def test_F03_safe_controls(self):
        self.assertTrue(single_match('area 54 m2 (6 m × 9 m)','area 54 m2 (6 m \x05 9 m)')[0])
        self.assertTrue(single_match('0.40 ± 0.03 µmol m−2 h−1','0.40 \x05 0.03 µmol m\x022 h\x021')[0])
        for wrong in ('0.41 ± 0.03','0.40 ± 0.04','-0.40 ± 0.03','0.4003'):
            self.assertFalse(single_match(wrong,'0.40 \x05 0.03')[0])
        self.assertFalse(single_match('arm-2','arm\x022')[0])
        self.assertFalse(single_match('4.00','-4.00',True)[0])
        self.assertFalse(single_match('4.0 ± 0.2','-4.0 ± 0.2',True)[0])
        self.assertFalse(single_match('4.00','14.00',True)[0])
        self.assertTrue(single_match('0.4 ± 0.03','0.4 \\x05 0.03')[0])
    def test_F04_concentration_and_negation(self):
        inv={'treatment_arms':[],'comparisons':[]};base=dict(outcome_domain='MBC',unit_reported='mg/kg',outcome_name_reported='microbial C',measurement_basis='not an ESM stock',quality_flags=[])
        for unit in ('mg/kg','g/kg'):
            r=normalize_row({**base,'unit_reported':unit,'measurement_basis':'ESM'},inv);self.assertNotIn('ambiguous_equivalent_soil_mass_layer',r['quality_flags'])
        for basis in ('not ESM','not an ESM stock','non-ESM','without ESM'):
            r=normalize_row({**base,'outcome_domain':'SOC','unit_reported':'Mg/ha','measurement_basis':basis},inv);self.assertNotIn('ambiguous_equivalent_soil_mass_layer',r['quality_flags'])
        r=normalize_row({**base,'outcome_domain':'SOC','unit_reported':'Mg/ha','measurement_basis':'ESM'},inv);self.assertIn('ambiguous_equivalent_soil_mass_layer',r['quality_flags'])
    def test_F05_native_printed_number(self):
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'tables.pdf';doc=fitz.open();p=doc.new_page(width=600,height=800)
            p.insert_text((40,100),'Table 1. Microbial biomass.');p.insert_text((320,100),'Table 2. Flux.');doc.save(f);doc.close()
            b={'pdf_path':str(f),'pdf_sha256':'hash'}
            hit=printed_table_binding(b,{'physical_page':1,'source_bbox_points':[40,120,280,300],'region_id':'table_p01_table_09'})
            self.assertEqual(hit['table_figure_id'],'Table 1')
    def sample(self,kind,ident,mean,error,time):
        return dict(arm_observation_id=ident,experiment_id='e',arm_id='a',outcome_domain='SOC',outcome_metric='carbon',measurement_year='2008',unit_reported='g/kg',mean_value=mean,uncertainty_value=error,uncertainty_type='SE',data_location_type=kind,timepoint_within_year=time,core_evidence_located=True,provenance=[{'quote':str(mean)+' ± '+str(error),'quote_match':True}])
    def test_F06_unique_cross_source_rounding(self):
        t=self.sample('table','t',.404,.034,'Average');b=self.sample('text','b',.4,.03,'seasonal average')
        kept,dup=deduplicate([b,t]);self.assertEqual(len(kept),1);self.assertEqual(kept[0]['arm_observation_id'],'t');self.assertEqual(kept[0]['duplicate_observation_ids'],['b'])
        for change in ({'measurement_year':'2009'},{'soil_depth_bottom_cm':10},{'stratum_label_reported':'wet'},{'mean_value':.7},{'uncertainty_type':'SD'}):
            self.assertEqual(len(deduplicate([t,{**b,**change}])[0]),2)
        self.assertEqual(len(deduplicate([{**t,'timepoint_within_year':'May'},{**b,'timepoint_within_year':'June'}])[0]),2)
    def test_R03_distinct_shared_panels_do_not_collapse(self):
        from gate import identity
        a=self.sample('figure','one',100,None,'April');b=self.sample('figure','two',130,None,'April')
        a.update(source_panel_pairing_key='figure:panel_c');b.update(source_panel_pairing_key='figure:panel_d')
        rows,duplicates=deduplicate([a,b]);self.assertEqual(len(rows),2);self.assertFalse(any(r.get('value_conflict') for r in rows));self.assertNotEqual(identity(a,False),identity(b,False))
        self.assertEqual(identity(a,False),identity({**a,'arm_id':'control'},False))
    def test_F06_global_background_is_not_a_subgroup(self):
        inv={'experiments':[{'experiment_id':'e'}],'site_registry':[{'site_id':'s'}],'comparisons':[],'treatment_arms':[{'arm_id':'a','arm_label_reported':'NT','management':{'crop_sequence':['wheat','pea']}}],'stratum_registry':[{'stratum_id':'rotation','stratum_label':'Wheat pea rotation','source_evidence_located':True},{'stratum_id':'soil','stratum_label':'Entisol sandy clay loam','source_evidence_located':True}]}
        a=self.sample('table','t',.4,.03,'average');b=self.sample('text','b',.4,.03,'average')
        a.update(outcome_domain='CE/SCE/CO2',outcome_metric='CO2 flux',unit_reported='g m−2 h−1',measurement_basis='chamber flux',stratum_id='soil',stratum_label_reported='Entisol sandy clay loam',crop_name='')
        b.update(outcome_domain='CE/SCE/CO2',outcome_metric='CO2 flux',unit_reported='g m−2 h−1',measurement_basis='flux per area per hour',stratum_id='rotation',stratum_label_reported='Wheat pea rotation',crop_name='not_reported')
        rr=[normalize_row(r,inv) for r in (a,b)];self.assertEqual(len(deduplicate(rr)[0]),1)
        inv['site_registry'].append({'site_id':'other'});self.assertEqual(normalize_row(a,inv)['stratum_id'],'soil')
    def test_F07_truncated_planning_falls_back(self):
        def fake(client,job,phase,index=0):
            if index==0:return {'status':'error','incomplete_details':{'reason':'max_output_tokens'}}
            if phase=='plan_map':return {'status':'complete','data':{'scopes':[{'scope_id':'p','locator':'top panel'}],'unresolved':[]}}
            return {'status':'complete','data':{'panels':[],'points':[],'unresolved':[],'excluded_series':[]}}
        receipts=[];r=plan_with_fallback(None,{'arms':[]},receipts,request_fn=fake)
        self.assertEqual(r['status'],'complete');self.assertEqual(len(receipts),3);self.assertIn('fallback',r)
    def test_F07_compact_axis_only_visible_indices(self):
        # Empty plan is legal; an undefined axis must fail, not invent slots.
        d={'panels':[],'axes':[],'series':[],'unresolved':[],'excluded_series':[]};self.assertEqual(expand_plan(d)['points'],[])
        d['series']=[{'panel_id':'p','axis_id':'x','arm_id':'a','observed_indices':[1],'locator':'x'}]
        with self.assertRaises(ValueError):expand_plan(d)
    def test_R01_WUE_denominators(self):
        inv={'treatment_arms':[],'comparisons':[]};keys=set()
        for label,expected in [('WUEg grain evapotranspiration','wue_et_grain'),('WUEb biomass evapotranspiration','wue_et_biomass'),('TEg transpiration efficiency','transpiration_efficiency_grain'),('PUE harvest-to-harvest water use','precipitation_use_efficiency_grain')]:
            r=normalize_row(dict(outcome_domain='WUE',outcome_name_reported=label,unit_reported='kg/ha/mm',quality_flags=[]),inv);self.assertEqual(r['outcome_metric'],expected);keys.add(r['measurement_basis'])
        self.assertEqual(len(keys),4)
    def test_added_water_graphs_keep_storage_and_available_water_distinct(self):
        inv={'treatment_arms':[],'comparisons':[]}
        r=[normalize_row(dict(outcome_domain='SWC',outcome_name_reported=s,unit_reported='mm',is_change_score=False,quality_flags=[]),inv) for s in ('soil water storage','plant available soil water (PASW)')]
        self.assertNotEqual(r[0]['outcome_metric'],r[1]['outcome_metric'])
    def test_R02_R04_conservative_dispersion(self):
        r={'uncertainty_value':.4,'uncertainty_type':'SE','error_status':'read','unit_reported':'g/kg'}
        self.assertEqual(sd_value(r,3)[1],'SE_sampling_scope_unresolved')
        self.assertIsNone(sd_value({**r,'uncertainty_n_scope':'independent_units_per_arm'},3)[1])
        self.assertEqual(sd_value({**r,'uncertainty_type':'unknown'},3)[1],'error_type_not_SD_or_SE')

if __name__=='__main__':unittest.main()
