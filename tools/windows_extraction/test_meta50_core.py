import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
import sys
import unittest

from meta50_adapter import BOOK,H,OUT,PK,TABLES,number,read,rows,sha
from meta50_build import snapshot
from meta50_gate import area_mass,scalar_unit,struct
from meta50_inventory import align_sources

class CohortChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pairs=rows(OUT/'一级配对.csv')
        cls.paper=rows(OUT/'50篇一级总盘点.csv')
        cls.exp=OUT/'exports'
    def test_frozen_files_preserved(self):
        self.assertEqual(snapshot(),read(OUT/'frozen_hashes.json'))
        self.assertFalse((H/'phase_b_control/approved.json').exists())
        self.assertFalse(list(OUT.rglob('approved.json')))
    def test_paper_counts_reconcile(self):
        self.assertEqual(sorted(r['paper_id'] for r in self.paper),[f'A{i}' for i in range(9701,9751)])
        ids=[(p['paper_id'],p['treatment_obs'],p['control_obs']) for p in self.pairs]
        self.assertEqual(len(set(ids)),len(ids))
        for s in self.paper:
            ps=[p for p in self.pairs if p['paper_id']==s['paper_id']]
            self.assertEqual(len(ps),int(s['unweighted_eligible']))
            self.assertEqual(sum(int(p['weighted']) for p in ps),int(s['weighted_eligible']))
            self.assertEqual(len(ps)-int(s['weighted_eligible']),int(s['unweighted_only']))
    def test_positive_and_negative_gates(self):
        for p in self.pairs:
            self.assertTrue(all(p[k] for k in ('experiment_id','unit','period','crop','treatment_page','control_page','control_locator','treatment_locator','outcome_id')))
            self.assertEqual(p['unweighted'],'1');self.assertFalse(p['mean_hold'])
            if p['weighted']=='1':
                for side in ('treatment','control'):
                    self.assertGreater(float(p[side+'_sd']),0)
                    self.assertGreaterEqual(float(p[side+'_n']),2)
                    self.assertIn(p[side+'_error_type'],('SD','SE','SEM'))
                    self.assertTrue(p[side+'_n_evidence'])
        p=[x for x in self.pairs if x['paper_id']=='A9746']
        self.assertEqual(len(p),24)
        self.assertTrue(all(x['treatment_arm_id'][-1]==x['control_arm_id'][-1] and x['contrast']=='联合干预' and x['weighted']=='0' for x in p))
        self.assertEqual(sum(x['paper_id']=='A9702' and x['family']=='Yield' for x in self.pairs),4)
        self.assertFalse(any(x['paper_id']=='A9702' and x['family']=='Yield' and '2016'==x['period'] for x in self.pairs))
        self.assertEqual(sum(x['paper_id']=='A9714' and x['family']=='Yield' and x['contrast']=='联合干预' for x in self.pairs),18)
        self.assertFalse(any(x['paper_id']=='A9704' and x['period']=='1993' for x in self.pairs))
    def test_signed_receipt_joins(self):
        source=rows(H/'core_offline_review/48篇候选补丁预览.csv')
        merged=rows(self.exp/'management_joined.csv')
        fact=rows(self.exp/'management_evidence.csv')
        rec=[r for r in fact if '_REC' in r['fact_id']]
        self.assertEqual(len(rec),146)
        for a in source:
            self.assertTrue(any(r['paper_id']==a['paper'] and r['source_quote']==a['receipt_wording'] and r['value_reported']==a['proposed_value'] and r['pdf_sha256']==a['pdf_sha256'] for r in rec))
        self.assertEqual(len({r['fact_id'] for r in merged}),len(fact))
        self.assertEqual({float(r['amount_numeric']) for r in merged if r['paper_id']=='A9702' and r['dimension']=='irrigation'},{631,672,696})
        self.assertEqual(len([r for r in fact if r['paper_id']=='A9714' and r['dimension']=='n_input']),20)
        self.assertEqual(len(rows(OUT/'papers/A9714/A9714表2逐格回接.csv')),54)
        self.assertEqual(len(rows(OUT/'A9716表2原文可免费回接.csv')),12)
    def test_locked_values_and_relative_paths(self):
        counts=Counter()
        for s in self.paper:
            pid=s['paper_id'];d=OUT/'papers'/pid;old=H/'papers'/pid/'delivery'/pid
            new=rows(d/'arm_observations.csv')
            for before,after in zip(rows(old/'arm_observations.csv'),new,strict=True):
                for k in ('mean_value','uncertainty_value','source_pdf_page','arm_id'):
                    if before[k]:self.assertEqual(before[k],after[k],(pid,k))
                self.assertEqual(after['paper_id'],pid)
                self.assertTrue(after['arm_observation_id'])
            ee=rows(d/'observation_evidence.csv')
            self.assertEqual({r['arm_observation_id'] for r in new},{r['arm_observation_id'] for r in ee})
            for r in ee:self.assertNotEqual(r['source_kind'],'figure')
            for g in rows(d/'digitization_log.csv') if (d/'digitization_log.csv').exists() else []:
                if g['data_file']:
                    self.assertFalse(Path(g['data_file']).is_absolute())
                    self.assertTrue((d/g['data_file']).is_file())
            for detail in read(d/'retained_field_details.json'):counts[detail['field']]+=1
        for k in ('baseline_ph','clay_pct','cropping_intensity_per_year'):self.assertGreater(counts[k],0)
    def test_contract_types(self):
        for t in TABLES[:5]:
            data=rows(self.exp/(t+'.csv'))
            for s in rows(BOOK/'variable_codebook.csv'):
                if s['table']!=t:continue
                k=s['variable']
                if k not in data[0]:continue
                vals=set(r[k] for r in data)-{''}
                if s['data_type'] in ('number','integer'):
                    self.assertTrue(all(number(v) is not None for v in vals),(t,k))
                if s['data_type']=='categorical' and '|' in s['allowed_values_or_range']:
                    self.assertFalse(vals-set(s['allowed_values_or_range'].split('|')),(t,k))
    def test_units_are_case_sensitive(self):
        def u(a,b,f,raw,v):
            return scalar_unit(dict(unit_reported=a,unit_standard=b,unit_conversion_factor=f,value_raw=raw,mean_value=v))
        self.assertEqual(u('Mg/ha','mg/ha',1,1,1),('',None))
        self.assertEqual(u('Mg/ha','Mg/ha',1,1,1),('Mg/ha',1))
        self.assertEqual(u('g/m2','kg/ha',10,2,20),('kg/ha',10))
    def test_cross_page_matching_and_ambiguity(self):
        k=tuple(str(i) for i in range(17))
        e={'row':{'sampling_event_id':'unique_crop_year_depth','paper_id':'p','experiment_id':'e','effect_cluster_id':'fam'},'g':{}}
        l,r=align_sources({k+('p1',):[e]},{k+('p2',):[e]})
        self.assertEqual(l.keys(),r.keys())
        l,r=align_sources({k+('p1',):[e],k+('p3',):[e]},{k+('p2',):[e]})
        self.assertFalse(l.keys() & r.keys())
if __name__=='__main__':unittest.main()
