"""Acceptance FIX-01..12 adversarial regressions, synthetic unless named real."""
import copy
import html
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from .assembly import assemble
from .canonical import key_values, normalize_row
from .comparisons import classify
from .fixtures import inventory
from .test_v6 import packet, row
from .ocr_interpreter import interpret, resolve_arm
from .figure_ingest import ingest as figures
from .replay_ingest import refresh_evidence
from .util import ROOT, PAIRING_RUNS, PAIRING_REPORT, read, sha256, write

class AcceptanceV8Tests(unittest.TestCase):
    def setUp(self):
        root=PAIRING_RUNS/'test_scratch';root.mkdir(parents=True,exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=root);self.folder=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)

    def base(self):
        inv=inventory(packet());src=inv['source_registry'][0]
        return inv,[row(g,src) for g in src['grid']]

    def dated(self, dates=(('June 1','June 8'),('June 1','June 8'))):
        inv,base=self.base();rows=[]
        for r,ds in zip(base,dates):
            for d in ds:
                q=copy.deepcopy(r);q.update(arm_observation_id=r['arm_observation_id']+d,timepoint_scope='date',timepoint_within_year=d);rows.append(q)
        return inv,rows

    def table(self, markup, native, *, region=None, no_bbox=False):
        import fitz
        inv,_=self.base()
        for arm in inv['treatment_arms']:arm['metadata']['crop_sequence']=['wheat']
        html=self.folder/'candidate.html';html.write_text(markup,encoding='utf8')
        pdf=self.folder/'source.pdf';doc=fitz.open();pg=doc.new_page();pg.insert_text((40,40),'Table 1');pg.insert_text((40,100),native);doc.save(pdf);doc.close()
        asset={'kind':'table','region_id':'table1','physical_page':1,'html_path':str(html),'source_bbox_points':None if no_bbox else [30,70,550,500]}
        if region is not None:asset['native_region_text']=region
        bundle={'pdf_path':str(pdf),'pdf_sha256':sha256(pdf),'assets':[asset],'sources':[
            {'source_id':'native1','kind':'native_pdf_text','physical_page':1,'text':native},
            {'source_id':'table_table1','kind':'archived_v190_table','physical_page':1,'text':markup}]}
        inv,rows,log=interpret({'paper_id':'SYNTH','pdf_sha256':sha256(pdf)},bundle,inv)
        core,pairs=assemble('SYNTH',inv,rows,self.folder/'assembled')
        return core['observations'],pairs,log

    def yield_table(self, values=('6.0 (99.0)','5.0 (99.0)')):
        return '<table><caption>Grain yield of wheat in 2000. Values are mean (SD).</caption><tr><th>Treatment</th><th>Grain yield (Mg/ha)</th></tr>'+''.join('<tr><td>'+a+'</td><td>'+v+'</td></tr>' for a,v in zip(('MOCK NT','MOCK CT'),values))+'</table>'

    def test_fix01_explicit_stratum_ids(self):
        inv,rows=self.base()
        for r,s in zip(rows,('continuous_cereal','cereal_fallow')):r.update(stratum_dimensions={},stratum_id=s)
        pairs=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertFalse(any(p['comparison_class']=='in_strict' or p['mean_tier_pass'] for p in pairs))

    def test_fix01_raw_stratum_audit_independent(self):
        from .audit_pairing_runs import strata_audit
        inv,rows=self.base();folder=self.folder/'papers'/'SYNTH'
        assemble('SYNTH',inv,rows,folder)
        selected=read(folder/'pairing_observations.json');selected[0]['stratum_label_reported']='Site A';selected[1]['stratum_label_reported']='Site B';write(folder/'pairing_observations.json',selected)
        result=strata_audit(self.folder)
        self.assertIn('raw:stratum_label_reported',result['crossing_records'][0]['fields'])

    def test_fix02_negative_balance_and_other_residual(self):
        for balance,other in [('no',[]),('partly',['other']),(False,[]),('false',[]),('yes',['other'])]:
            with self.subTest(balance=balance,other=other):
                inv,rows=self.base()
                for a in inv['treatment_arms']:a['metadata'].update(n_fertilizer_kg_ha=100,irrigation_regime='rainfed',weed_control_method='herbicide')
                inv['comparisons'][0]['metadata'].update(cointerventions_balanced=balance,other_differences=other)
                cls=classify(*inv['treatment_arms'],inv['comparisons'])
                self.assertNotIn(cls['comparison_class'],('in_strict','in_broad_joint'))
                self.assertFalse(any(p['mean_tier_pass'] for p in assemble('SYNTH',inv,rows,self.folder)[1]))

    def test_fix02_r01_uses_resolved_tillage(self):
        inv,rows=self.base()
        for a in inv['treatment_arms']:a['metadata']['tillage_category']='unclear'
        pairs=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertEqual(len(pairs),1);self.assertNotIn('R01',pairs[0]['flag_codes'])

    def test_fix03_asymmetric_dates(self):
        inv,rows=self.dated((('June 1','June 8'),('June 1',)))
        pairs=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertEqual(len(pairs),1);p=pairs[0]
        self.assertEqual(p['timepoint_scope'],'repeated_measures');self.assertEqual(len(p['aligned_timepoints']),1)
        self.assertEqual(p['unmatched_dates'],{'treatment':['June 8'],'control':[]})
        inv,rows=self.dated((('June 1',),('June 1',)))
        unused=copy.deepcopy(inv['treatment_arms'][1]);unused.update(arm_id='unused_control',arm_label_reported='MOCK CT unused')
        inv['treatment_arms'].append(unused)
        single=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertEqual(len(single),1);self.assertEqual(single[0]['timepoint_scope'],'single_date_in_season')

    def test_fix03_disjoint_dates(self):
        inv,rows=self.dated((('June 1','June 8'),('July 1','July 8')))
        pairs=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertFalse(any(p['mean_tier_pass'] or p['n_weighted_tier_pass'] for p in pairs))
        if pairs:self.assertTrue(all('no_aligned_dates' in p['scientific_pairing_blockers'] for p in pairs))
        else:self.assertTrue(any(r['first_mismatching_key_field']=='timepoint_key' for r in read(self.folder/'unpaired_observations_diagnostic.json')))

    def test_fix03_duplicate_date_conflicts(self):
        inv,rows=self.dated();bad=copy.deepcopy(rows[0]);bad.update(arm_observation_id='duplicate',mean_value=99);rows.append(bad)
        pairs=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertEqual(len(pairs),1);self.assertIn('H05',pairs[0]['flag_codes']);self.assertFalse(pairs[0]['mean_tier_pass'])
        self.assertNotIn('duplicate',{r['arm_observation_id'] for r in read(self.folder/'pairing_observations.json')})

    def test_fix03_real_sc5eb_2005_shared_dates(self):
        from .identity_sources import IdentitySources
        from .replay_ingest import inventory_at,select_replay
        ids=IdentitySources();p=ids.resolve('Sc5eb304a94180de2');bundle=ids.bundle(p);inv,_=inventory_at(select_replay(p))
        inv,rows,_=figures(p,bundle,inv)
        pairs=assemble(p['paper_id'],inv,rows,self.folder)[1]
        recovered=[p for p in pairs if p['year']=='2005' and p['timepoint_scope']=='repeated_measures' and any(t['date'] in ('2005-05-09','2005-03-08') for t in p['aligned_timepoints'])]
        self.assertEqual(len(recovered),3);self.assertTrue(all(not p['mean_tier_pass'] for p in recovered))
        empty=[p for p in pairs if p['year']=='2005' and p['timepoint_scope']=='repeated_measures' and not p['aligned_timepoints']]
        self.assertEqual(len(empty),1);self.assertIn('no_aligned_dates',empty[0]['scientific_pairing_blockers'])

    def test_fix04_later_member_flags_and_evidence(self):
        for code in ('H12','H01','H02','H04','H05','H07','H09','H11','R04','W02','W03'):
            with self.subTest(code=code):
                inv,rows=self.dated();rows[1].update(flag_codes=[code],flag_reasons={code:['member evidence']},local_validation_errors=['member error'])
                p=assemble('SYNTH',inv,rows,self.folder)[1][0]
                self.assertIn(code,p['flag_codes']);self.assertIn('member evidence',p['flag_reasons'][code])
                member=p['treatment_repeated_measurements'][1]
                self.assertIn(code,member['flag_codes']);self.assertEqual(member['local_validation_errors'],['member error'])
                self.assertIn('n_evidence',member)
                if code.startswith('H'):self.assertFalse(p['mean_tier_pass'])

    def test_fix05_dated_columns_equal_and_unequal(self):
        for value in ('6.0','7.0'):
            with self.subTest(value=value):
                markup='<table><caption>Grain yield of wheat in 2000</caption><tr><th>Treatment</th><th>Grain yield (Mg/ha), June 1</th><th>Grain yield (Mg/ha), June 8</th></tr><tr><td>MOCK NT</td><td>6.0</td><td>'+value+'</td></tr><tr><td>MOCK CT</td><td>5.0</td><td>5.0</td></tr></table>'
                rows,pairs,_=self.table(markup,'wheat 2000 June 1 June 8 6.0 7.0 5.0')
                self.assertEqual(len(pairs),1);self.assertEqual(pairs[0]['timepoint_scope'],'repeated_measures')
                self.assertEqual(len(pairs[0]['aligned_timepoints']),2);self.assertNotIn('H05',pairs[0]['flag_codes'])
                self.assertTrue(all(r['timepoint_scope']=='date' for r in rows))

    def test_fix05_unresolved_sibling_timepoint(self):
        markup='<table><caption>Grain yield of wheat in 2000</caption><tr><th>Treatment</th><th>Grain yield (Mg/ha), June 1</th><th>Grain yield (Mg/ha), next sampling</th></tr><tr><td>MOCK NT</td><td>6</td><td>7</td></tr><tr><td>MOCK CT</td><td>5</td><td>5</td></tr></table>'
        rows,_,log=self.table(markup,'wheat 2000 June 1 next sampling 6 7 5')
        self.assertTrue(any('timepoint_unresolved' in f.get('fields',[]) for f in log['tables'][0]['cell_flags']))
        self.assertTrue(all(r['timepoint_scope']=='date' for r in rows))

    def test_fix06_short_and_overflow_body_rows(self):
        for body in ('<td>150</td>','<td>12</td><td>150</td><td>99</td>'):
            with self.subTest(body=body):
                markup='<table><caption>Soil carbon, wheat 2000 0-5 cm</caption><tr><th>Treatment</th><th>SOC (g/kg)</th><th>MBC (mg/kg)</th></tr><tr><td>MOCK NT</td>'+body+'</tr><tr><td>MOCK CT</td><td>10</td><td>100</td></tr></table>'
                rows,_,log=self.table(markup,'wheat 2000 0-5 cm 12 150 99 10 100')
                self.assertEqual(log['tables'][0].get('flag'),'FLAG_OCR_BOUNDARY_OR_SHAPE');self.assertFalse(rows)
                self.assertTrue(log['tables'][0]['new_a1_blocked'])

    def test_fix07_parenthetical_factors(self):
        inv,_=self.base();inv['treatment_arms'][0]['arm_label_reported']='NT (N100)'
        self.assertIsNone(resolve_arm('NT (N0)',inv))
        inv['treatment_arms'][0]['arm_label_reported']='NT'
        self.assertEqual(resolve_arm('No-tillage (NT)',inv)['arm_id'],'a')
        self.assertEqual(resolve_arm('NT (no tillage)',inv)['arm_id'],'a')
        for label in ('NT (+R)','NT (CC)','NT (Site A)'):self.assertIsNone(resolve_arm(label,inv))

    def test_fix08_unknown_arm_value_grammar(self):
        for value in ('9.0 (0.6)','8-9','<LOD','8/9'):
            with self.subTest(value=value):
                markup='<table><caption>Wheat in 2000. Values are mean (SD).</caption><tr><th>Outcome</th><th>MOCK NT</th><th>MOCK CT</th><th>UNKNOWN_ARM</th></tr><tr><td>Grain yield (Mg/ha)</td><td>6.0 (0.5)</td><td>5.0 (0.4)</td><td>'+html.escape(value)+'</td></tr></table>'
                rows,_,log=self.table(markup,'Wheat 2000 6.0 5.0 9.0 0.5 0.4 0.6 8')
                self.assertEqual(log['tables'][0].get('flag'),'AMBIGUOUS_HEADER_OR_ARM');self.assertFalse(rows)
                self.assertGreaterEqual(log['tables'][0]['raw_numeric_cell_count'],3)

    def test_fix09_micro_units_end_to_end(self):
        for unit in ('µg C/g','μg C g-1','ug/g','ng/g','Mg C ha$^{-1}$'):
            with self.subTest(unit=unit):
                markup='<table><caption>MBC of wheat in 2000 0-5 cm</caption><tr><th>Treatment</th><th>MBC ('+unit+')</th></tr><tr><td>MOCK NT</td><td>150</td></tr><tr><td>MOCK CT</td><td>100</td></tr></table>'
                rows,_,log=self.table(markup,'wheat 2000 0-5 cm 150 100')
                if unit=='ng/g':
                    self.assertFalse(rows);self.assertTrue(any('unit_unresolved' in c.get('fields',[]) for c in log['tables'][0]['cell_flags']))
                else:
                    self.assertEqual(len(rows),2)
                    if unit=='Mg C ha$^{-1}$':
                        self.assertTrue(all(r['unit_conversion_factor']==1000 and r['outcome_metric']=='mbc_stock' for r in rows))
                        self.assertEqual(rows[0]['unit_reported'],'Mg C ha-1')
                    else:
                        self.assertTrue(all(r['unit_conversion_factor']==1 for r in rows))
                        self.assertEqual(rows[0]['unit_reported'],unit)
                    self.assertIn(unit,rows[0]['unit_printed_context'])

    def test_fix10_inline_sd_native_region(self):
        rows,pairs,_=self.table(self.yield_table(),'Wheat 2000 6.0 5.0 0.5 99.0',region='Wheat 2000 6.0 5.0 0.5')
        self.assertFalse(any(p['var_weighted_tier_pass'] for p in pairs))
        self.assertFalse(any(r.get('sd_standard')==99000 for r in rows))
        if rows:self.assertTrue(all(r['native_token_scope']=='table_region' for r in rows))

    def test_fix10_dispersion_row_sd(self):
        markup='<table><caption>Grain yield of wheat in 2000</caption><tr><th>Outcome</th><th>MOCK NT</th><th>MOCK CT</th></tr><tr><td>Grain yield (Mg/ha)</td><td>6.0</td><td>5.0</td></tr><tr><td>SD</td><td>99.0</td><td>99.0</td></tr></table>'
        rows,pairs,_=self.table(markup,'Wheat 2000 6.0 5.0 0.5')
        self.assertFalse(any(p['var_weighted_tier_pass'] for p in pairs));self.assertFalse(any(r.get('sd_standard')==99000 for r in rows))

    def test_fix10_replay_uncertainty_token(self):
        inv,rows=self.base()
        for r in rows:
            r['uncertainty_value']=99.0
            refresh_evidence(r,{'sources':[{'kind':'native_pdf_text','physical_page':1,'text':'6.0 5.0 0.5'}]})
        pairs=assemble('SYNTH',inv,rows,self.folder)[1]
        self.assertFalse(any(p['var_weighted_tier_pass'] for p in pairs));self.assertFalse(any(r.get('sd_standard')==99000 for r in rows))

    def test_fix11_panel_residual_isolation(self):
        inv,_=self.base()
        for a,label in zip(inv['treatment_arms'],('Treatment','Control')):a['label_aliases']=[label];a['metadata']['crop_sequence']=['wheat']
        data={'figure_key':'F1','panels':[]}
        for panel,label,val in [('NT Site A','Treatment',6),('CT Site B','Control',5)]:
            data['panels'].append({'panel_label':panel,'outcome':'Grain yield','unit':'Mg/ha','series':[{'label':label,'statistic':'mean','error_type':'not_reported','points':[{'value':val,'year':2000,'crop':'wheat'}]}]})
        fp=self.folder/'figure.json';write(fp,data)
        paper={'paper_id':'SYNTH','pdf_sha256':'synthetic','identity':{'figures':[{'source_branch':'test','figures':[{'source_result_path':str(fp),'sha256':sha256(fp),'figure_key':'F1'}]}]}}
        inv,rows,_=figures(paper,{},inv)
        self.assertFalse(any(p['mean_tier_pass'] for p in assemble('SYNTH',inv,rows,self.folder)[1]))
        self.assertEqual([r['stratum_dimensions']['figure_panel_residual'] for r in rows],['site a','site b'])

    def test_fix12_none_bbox(self):
        rows,_,log=self.table(self.yield_table(('6.0 (0.5)','5.0 (0.5)')),'Wheat 2000 6.0 5.0 0.5',no_bbox=True)
        self.assertEqual(len(rows),2);self.assertEqual(log['tables'][0]['status'],'parsed')

    def test_fix12_main_launch_hash(self):
        out=self.folder/'cli'
        cmd=['C:/Python314/python.exe','-B','-m','extraction_v6.launch','--execution-mode','offline','--manifest',str(PAIRING_REPORT/'manifests/saved_response.json'),'--table-mode','replay_observations','--figure-tier','none','--run-dir',str(out)]
        result=subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        hashes=read(out/'run_manifest.json')['runtime_code_sha256']
        self.assertEqual(hashes.get(str((ROOT/'extraction_v6/launch.py').resolve())),sha256(ROOT/'extraction_v6/launch.py'))

if __name__=='__main__':unittest.main()
