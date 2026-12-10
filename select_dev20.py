"""Freeze a seeded development sample before seeing any new OCR outputs."""
from pathlib import Path
import json,random,hashlib,shutil,collections
ROOT=Path(__file__).resolve().parents[3]
OUT=ROOT/'reports/ocr_general_v150_20261112'
def read(p):return json.loads(p.read_text(encoding='utf-8'))
def main():
    OUT.mkdir(exist_ok=True);out=OUT/'input';out.mkdir(exist_ok=True)
    inventory=[json.loads(s) for s in (ROOT/'reports/ocr20_colab_20261112/final_sample/inventory.jsonl').read_text(encoding='utf-8').splitlines()]
    old=read(ROOT/'reports/ocr20_colab_20261112/final_sample/selected20.json')
    excluded={r['sha256'] for r in old}|set(read(ROOT/'reports/ocr20_L4_20261111/runner_v140/t4_reference.json')['source_sha256'].values())
    pool=[r for r in inventory if r['sha256'] not in excluded]
    def stratum(r):
        if r.get('sparse_text_pages'):return 'sparse_native_text'
        if r.get('invalid_encoding_pages'):return 'invalid_native_encoding'
        t=r['table_caption_count'];f=r['figure_caption_count']
        return ('tables_0_2' if t<=2 else 'tables_3_5' if t<=5 else 'tables_6_plus')+'__'+('figures_0_2' if f<=2 else 'figures_3_plus')
    strata=collections.defaultdict(list)
    for r in pool:strata[stratum(r)].append(r)
    regular={k:v for k,v in strata.items() if not k.startswith(('sparse_','invalid_'))}
    # Proportional largest-remainder allocation of 18 ordinary PDFs, plus two
    # deliberately oversampled anomaly cases. These are a development set.
    total=sum(map(len,regular.values()));alloc={k:int(18*len(v)/total) for k,v in regular.items()}
    for k in sorted(regular,key=lambda k:(18*len(regular[k])/total-alloc[k],k),reverse=True)[:18-sum(alloc.values())]:alloc[k]+=1
    alloc.update(sparse_native_text=1,invalid_native_encoding=1)
    rng=random.Random(202611120150);selected=[]
    for k in sorted(alloc):
        values=sorted(strata[k],key=lambda r:r['sha256'])
        for r in rng.sample(values,alloc[k]):selected.append({**r,'sampling_stratum':k})
    rng.shuffle(selected);assert len(selected)==20
    for i,r in enumerate(selected,1):
        r['code']=f'D{i:03d}';r['pdf']='pdfs/'+r['code']+'.pdf'
        dest=out/r['pdf'];dest.parent.mkdir(exist_ok=True)
        original=Path(r['path']);assert hashlib.sha256(original.read_bytes()).hexdigest()==r['sha256']
        shutil.copyfile(original,dest)
    sample={'version':'1.5.0-dev','role':'training_development_only_not_independent_validation','seed':202611120150,'population':len(inventory),'excluded_previous_papers':len(excluded),'excluded_sha256':sorted(excluded),'allocation':alloc,'pool_strata':{k:len(v) for k,v in strata.items()},'selected':selected,'max_papers':20,'allow_full_corpus':False,'notes':['Counts are caption proxies, not image/table ground truth.','Two native-text anomalies deliberately oversampled.','No tuning on these papers has occurred before this selection.']}
    for p in [OUT/'selection_manifest.json',out/'sample_manifest.json']:p.write_text(json.dumps(sample,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'selected':20,'pages':sum(r['pages'] for r in selected),'table_caption_proxy':sum(r['table_caption_count'] for r in selected),'figure_caption_proxy':sum(r['figure_caption_count'] for r in selected),'excluded':len(excluded),'allocation':alloc,'bytes':sum(r['size'] for r in selected)},ensure_ascii=False))
if __name__=='__main__':main()
