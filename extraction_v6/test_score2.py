"""Offline SCORE2 regressions: real free-text labels and conservative boundaries."""
import copy
import unittest

from .score_dev30 import (CORE, RUN, arms_match, compatible, descriptor, first_blocking_rule,
    load_benchmark, outcome_summaries, read, scalar_result, score_pairs, defect_profile)


def comparison(**changes):
    return dict({'outcome':'grain yield','treatment_label':'NT','control_label':'CT',
        'year_or_season':'2008','depth':'','aggregation_basis':'cell',
        'measurement_basis':'reported_basis','crop':'wheat','site':'','experiment':''},**changes)


def reference(rid='ref',**changes):
    row={'id':rid,'paper_id':'TEST','included':True,'invalid':False,
        'comparison':comparison(),'values':{'treatment_mean_standard':6000,'control_mean_standard':5000,
            'treatment_n':3,'control_n':3,'treatment_sd_standard':500,'control_sd_standard':400,'unit_standard':'kg/ha'},
        'values_status':'resolved','values_label':'model_2of2_unverified',
        'basis':'dual_checker_enumeration','item':{}}
    row.update(changes)
    return row


def candidate(ref=None,**changes):
    ref=ref or reference()
    return dict({**ref['comparison'],**ref['values'],'paper_id':ref['paper_id'],'pair_id':'candidate'},**changes)


class Score2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.refs={r['id']:r for r in load_benchmark()[0]}

    def test_real_huldenberg_missing_year_is_a_defect(self):
        pid='S1441e4187d5329a7'
        refs=[r for r in self.refs.values() if r['paper_id']==pid]
        pairs=read(RUN/'papers'/pid/'pairs.json')
        self.assertEqual(pairs[0]['site_name_reported'],'Experimental field near Huldenberg')
        s=score_pairs(pairs,refs)
        self.assertEqual(len(s['matches']),1)
        self.assertEqual(s['field_defects'],{'year_missing_candidate':1})
        self.assertEqual(s['recall']['mixed_reference']['captured_correctly']['numerator'],0)

    def test_ezeiza_site_wording_never_blocks_single_site(self):
        ref=reference(comparison=comparison(site='Ezeiza',experiment='Ezeiza tillage trial established 2006'))
        p=candidate(ref,site='Ezeiza Atomic Center',experiment='')
        self.assertEqual(score_pairs([p],[ref])['matches'],{'ref':0})

    def test_akron_reported_basis_fixed_depth_and_bulk_label(self):
        ref=reference(comparison=comparison(outcome='SOC stock',site='Akron Colorado',
            depth='0-5 cm',measurement_basis='fixed_depth',carbon_pool='bulk_soil'))
        p=candidate(ref,site='Akron research plots',measurement_basis='Organic C stock',
            carbon_pool_label='bulk soil organic c')
        self.assertTrue(compatible(p,ref['comparison']))
        self.assertEqual(score_pairs([p],[ref])['matches'],{'ref':0})

    def test_watkinsville_arms_token_containment(self):
        a={'treatment_label':'No tillage; summer grain/winter cover crop; Ungrazed'}
        b={'treatment_label':'No tillage, Ungrazed'}
        self.assertTrue(arms_match(a,b,'treatment_label'))
        self.assertTrue(arms_match(b,a,'treatment_label'))
        self.assertFalse(arms_match(a,{'treatment_label':'No tillage, Grazed'},'treatment_label'))

    def test_arm_short_tokens_abbreviations_and_signs(self):
        def match(a,b):return arms_match({'treatment_label':a},{'treatment_label':b},'treatment_label')
        self.assertFalse(match('tillage','no tillage'))
        self.assertTrue(match('NT','No tillage (NT)'))
        self.assertFalse(match('NT','No tillage (CT)'))
        self.assertFalse(match('NT + residue','NT - residue'))
        self.assertFalse(match('no tillage (NT)','no tillage extra (ZT)'))

    def test_wheat_crop_with_ambiguous_rotation(self):
        self.assertTrue(compatible(comparison(crop='wheat'),comparison(crop='after wheat harvest in soybean-wheat')))
        self.assertFalse(compatible(comparison(crop='wheat'),comparison(crop='maize')))
        self.assertTrue(compatible(comparison(crop='corn'),comparison(crop='maize')))
        self.assertTrue(compatible(comparison(crop=''),comparison(crop='wheat')))

    def test_explicit_basis_conflicts_only(self):
        base=comparison(outcome='SOC stock')
        self.assertTrue(compatible(dict(base,measurement_basis='reported_basis'),dict(base,measurement_basis='fixed_depth')))
        self.assertTrue(compatible(dict(base,measurement_basis='unclear'),dict(base,measurement_basis='equivalent soil mass')))
        self.assertFalse(compatible(dict(base,measurement_basis='esm'),dict(base,measurement_basis='fixed_depth')))
        self.assertTrue(compatible(dict(base,measurement_basis='no equivalent soil mass correction stated'),dict(base,measurement_basis='fixed_depth')))
        self.assertFalse(compatible(dict(base,measurement_basis='change'),dict(base,measurement_basis='level')))
        self.assertFalse(compatible(dict(base,measurement_basis='rate'),dict(base,measurement_basis='stock')))

    def test_swc_explicit_definitions_and_unclear(self):
        base=comparison(outcome='soil water content')
        self.assertTrue(compatible(base,dict(base,measurement_basis='volumetric')))
        self.assertFalse(compatible(dict(base,measurement_basis='gravimetric'),dict(base,measurement_basis='volumetric')))
        self.assertFalse(compatible(dict(base,measurement_basis='volumetric'),comparison(outcome='soil water storage')))

    def test_efficiency_denominators_remain_separate(self):
        self.assertFalse(compatible(comparison(outcome='WUE_ET'),comparison(outcome='WP_irrigation')))
        self.assertTrue(compatible(comparison(outcome='water use efficiency'),comparison(outcome='WUE_ET')))

    def test_fraction_conflicts_and_unknown_pool(self):
        bulk=comparison(outcome='SOC concentration',carbon_pool='bulk_soil')
        clay=dict(bulk,carbon_pool='particle_size_fraction',carbon_pool_label='clay')
        self.assertTrue(compatible(dict(bulk,carbon_pool_label='whole soil soc'),bulk))
        self.assertFalse(compatible(clay,bulk))
        self.assertFalse(compatible(clay,dict(clay,carbon_pool_label='sand')))
        self.assertTrue(compatible(dict(clay,carbon_pool='unclear',carbon_pool_label=''),bulk))

    def test_missing_year_uniqueness_and_scalar_assessment(self):
        ref=reference();p=candidate(ref,year_or_season='')
        s=score_pairs([p],[ref])
        self.assertEqual(s['matches'],{'ref':0})
        self.assertEqual(s['matched_core_values']['numerator'],6)
        self.assertEqual(s['recall']['mixed_reference']['captured_correctly']['numerator'],0)
        self.assertEqual(score_pairs([p,candidate(ref,pair_id='known')],[ref])['matches'],{})
        other=reference('other',comparison=comparison(year_or_season='2009'))
        self.assertEqual(score_pairs([p],[ref,other])['matches'],{})

    def test_real_wakan_kawo_and_foggia_vasto_still_separate(self):
        for pid,ids,site in [
            ('S48716133d80e8bb7',['sc_075d22cb85e0e34eef21bc9f','sc_c0ce103f8db905edeeb37bd4'],'Wakan'),
            ('S528dae5dc9bcf333',['sc_0fe6c10e31a4a0e3ed5c8f10','sc_242705710e32839f6580cbb7'],'Foggia')]:
            refs=[self.refs[pid+':'+rid] for rid in ids]
            p=candidate(refs[0],site=site,experiment='')
            with self.subTest(site=site):
                self.assertEqual(score_pairs([p],refs)['matches'],{refs[0]['id']:0})
                self.assertEqual(score_pairs([dict(p,site='')],refs)['matches'],{})
                self.assertEqual(score_pairs([p,dict(p,pair_id='duplicate')],refs)['matches'],{})

    def test_multisite_context_blocks_even_unique_wrong_site(self):
        a=reference(comparison=comparison(site='Wakan'))
        b=reference('b',comparison=comparison(site='Kawo',year_or_season='2009'))
        p=candidate(a,site='Kawo')
        self.assertEqual(score_pairs([p],[a,b])['matches'],{})
        self.assertEqual(score_pairs([dict(p,site='')],[a,b])['matches'],{'ref':0})

    def test_multiple_experiments_disambiguate(self):
        a=reference(comparison=comparison(experiment='Experiment Alpha'))
        b=reference('b',comparison=comparison(experiment='Experiment Beta'))
        p=candidate(a,experiment='Alpha long-term trial')
        self.assertEqual(score_pairs([p],[a,b])['matches'],{'ref':0})
        self.assertEqual(score_pairs([dict(p,experiment='')],[a,b])['matches'],{})

    def test_invalid_and_unmatched_precision_bounds(self):
        bad=reference(included=False,invalid=True)
        unknown=candidate(bad,pair_id='unknown',year_or_season='2009')
        s=score_pairs([candidate(bad),unknown],[bad])
        self.assertEqual(s['precision']['counts'],{'invalid':1,'unknown':1})
        self.assertEqual((s['precision']['lower'],s['precision']['upper']),(0,.5))

    def test_both_versions_convert_units_once(self):
        ref=reference()
        p=candidate(ref,unit_standard='Mg/ha',treatment_mean_standard=6,control_mean_standard=5,
            treatment_sd_standard=.5,control_sd_standard=.4)
        self.assertTrue(scalar_result(p,ref)[1])
        slots,ok=scalar_result(candidate(ref),ref)
        self.assertTrue(ok);self.assertEqual(slots[0]['actual'],6000)

    def test_single_checker_not_promoted_into_headline(self):
        ref=reference(values_label='single_checker_enumeration')
        s=score_pairs([candidate(ref)],[ref])
        self.assertEqual(s['matched_core_values']['denominator'],0)
        self.assertEqual(s['matched_core_values']['not_assessed'],6)
        self.assertEqual(s['matched_core_values_all_resolved_bases']['numerator'],6)

    def test_numeric_values_do_not_break_identity_ties(self):
        ref=reference();a=candidate(ref);b=candidate(ref,pair_id='wrong-values',treatment_mean_standard=99999)
        self.assertEqual(score_pairs([a,b],[ref])['matches'],{})

    def test_group_summary_preserves_full_graph_ambiguities(self):
        ref=reference();other=reference('other')
        p=candidate(ref);s=score_pairs([p],[ref,other])
        g=outcome_summaries(s,[p],[ref,other])['grain_yield']
        self.assertEqual(g['recall']['numerator'],0)

    def test_repeated_measurements_and_depth_conflicts_stay_blocked(self):
        a=comparison(timepoint_scope='repeated_measures',timepoint='repeated_measures')
        self.assertFalse(compatible(a,comparison(timepoint_scope='seasonal')))
        self.assertFalse(compatible(comparison(depth='0-5 cm'),comparison(depth='5-10 cm')))

    def test_real_p4_queue_pair_id_linking(self):
        pid='S090ab73603784e97'
        pairs=read(RUN/'papers'/pid/'pairs.json')
        queue=read(RUN/'papers'/pid/'review_queue.json')
        profile=defect_profile(RUN,pairs,{pid})
        byid={r['pair_id']:r for r in profile['per_pair']}
        direct=[q for q in queue if q.get('pair_id')]
        self.assertTrue(direct)
        for q in direct:
            self.assertIn(q['code'],byid[q['pair_id']]['linked_review_queue_codes'])
        self.assertGreaterEqual(profile['review_queue_linked_records'],len(direct))
        self.assertEqual(next(r['pairs'] for r in profile['linked_review_queue_codes_per_pair'] if r['code']=='R02'),len(pairs))


if __name__=='__main__':unittest.main()
