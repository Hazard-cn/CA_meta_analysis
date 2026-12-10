"""Enumerate every outcome string in frozen benchmark CSV/JSON files, offline."""
import csv
import json
from collections import defaultdict
from .util import BENCHMARK,RUN,write,sha256
from .outcomes import canonical_outcome

OUTCOME_KEYS={'outcome','outcome_name_reported','outcome_metric'}

def frozen_outcome_names():
    names=defaultdict(set);csv.field_size_limit(100000000)
    def scan(value,source):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in OUTCOME_KEYS and isinstance(item,str) and item:names[item].add(source)
                elif key.endswith('_json') and isinstance(item,str) and item:
                    try:scan(json.loads(item),source)
                    except ValueError:pass
                else:scan(item,source)
        elif isinstance(value,list):
            for item in value:scan(item,source)
    for path in sorted(BENCHMARK.iterdir()):
        if path.suffix=='.csv':
            with path.open(encoding='utf-8-sig',newline='') as handle:
                for row in csv.DictReader(handle):scan(row,path.name)
        elif path.suffix=='.json':scan(json.loads(path.read_text('utf-8-sig')),path.name)
    return names

def main():
    names=frozen_outcome_names()
    rows=[{'outcome_name':name,**canonical_outcome(name),'benchmark_files':';'.join(sorted(names[name]))} for name in sorted(names)]
    path=RUN/'fix_r2/OUTCOME_MAP.csv';path.parent.mkdir(exist_ok=True)
    with path.open('w',encoding='utf-8-sig',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    write(RUN/'fix_r2/outcome_audit.json',{'rows':len(rows),'path':str(path),'sha256':sha256(path),
        'unresolved':[r['outcome_name'] for r in rows if r['mapping_status']!='resolved'],
        'scope':'Every nonempty outcome/outcome_name_reported/outcome_metric string, recursively including JSON fields, in all frozen benchmark CSV and JSON files. Name-only mapping; a reference measurement_basis can resolve an ambiguous efficiency definition.',
        'provider_calls':0,'source_accuracy_verified':False,'analysis_ready':False})
    print(json.dumps({'rows':len(rows),'domains':{d:sum(r['outcome_domain']==d for r in rows) for d in sorted({r['outcome_domain'] for r in rows})},
        'unresolved':[r['outcome_name'] for r in rows if r['mapping_status']!='resolved']},ensure_ascii=False))

if __name__=='__main__':main()
