"""Refresh estimates from already frozen original-PDF packets, zero spend."""
from .util import RUN,read,write,packed
from .prepare import estimate
from .compact import size_profile
from .offline import network_denied
from .test_no_ocr import deny_ocr_reads

def main():
    with network_denied() as attempts,deny_ocr_reads() as reads:
        old=read(RUN/'cost_estimate.json')
        estimates=[estimate(read(RUN/'packets'/e['paper_id']/'packet.json')) for e in old['papers']]
        summary={**old,'papers':estimates,'first_pass_total_usd':sum(e['first_pass_usd'] for e in estimates),
            'all_rework_total_usd':sum(e['all_rework_usd'] for e in estimates)}
        summary['mean_first_pass_usd']=summary['first_pass_total_usd']/len(estimates)
        summary['mean_all_rework_usd']=summary['all_rework_total_usd']/len(estimates)
        summary['assumptions']=old['assumptions'].split(' P1 inventory output:')[0]+(
            ' P1 inventory output: complete strict-schema compact capacity scenario, with 8 arms, 6 years, 3 depths, '
            '2 crops and 3 pools in one dense source plus 16 cells in every other source allowance. One source per page '
            '(at least 3); full design/arm/site/metric/comparison metadata and long source labels; explicit unsampled-cell exclusion. '
            'UTF-8 bytes/3 plus 4096 output reasoning tokens, with no ceiling clamp. These synthetic scenarios exceed the '
            'prepared numeric-cell allowances and are not actual paper inventories. Output saturation is explicit and contained '
            'without retry. Terra exact tokenization is unavailable offline. No prepared scenario exceeds 32768 output tokens.')
        summary['output_saturation_risk']=any(e['output_saturation_risk'] for e in estimates)
        write(RUN/'cost_estimate.json',summary)
        profiles=[]
        for e in sorted(estimates,key=lambda e:e['estimated_cell_count'],reverse=True)[:5]:
            profile=size_profile(e['estimated_cell_count'],e['pages'])
            path=RUN/'fix_r2/inventory_scenarios'/(e['paper_id']+'.json')
            write(path,profile.pop('inventory'))
            profiles.append({'paper_id':e['paper_id'],'pages':e['pages'],'fixture_path':str(path),**profile})
        write(RUN/'fix_r2/inventory_capacity.json',{'densest_five':profiles,
            'all_papers':[{'paper_id':e['paper_id'],**e['inventory_capacity']} for e in estimates],
            'split_required_for_prepared_scenarios':summary['output_saturation_risk'],
            'provider_calls':0,'network_attempts':len(attempts),'read_guard_accesses':len(reads),
            'limitation':'Synthetic complete inventories, not a source-verified cell census or exact Terra tokenizer measurement.'})
    print(packed({'first_pass_total_usd':summary['first_pass_total_usd'],'all_rework_total_usd':summary['all_rework_total_usd'],
        'max_first_pass_usd':max(e['first_pass_usd'] for e in estimates),'max_all_rework_usd':max(e['all_rework_usd'] for e in estimates),
        'output_saturation_risk':summary['output_saturation_risk'],'network_attempts':len(attempts),'read_guard_accesses':len(reads)}))

if __name__=='__main__':main()
