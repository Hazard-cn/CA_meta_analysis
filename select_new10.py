"""Seeded, pre-inference selection. Exclude all recorded preceding OCR samples."""
from pathlib import Path
from collections import defaultdict
from datetime import datetime,timezone
import json,hashlib,random,shutil,re
ROOT=Path(__file__).resolve().parents[3]
OUT=ROOT/'reports/ocr_v160_new10_20261112'
def read(p):return json.loads(p.read_text(encoding='utf-8'))
def norm(r):return re.sub(r'[^a-z0-9]','',Path(r.get('name',r.get('path',''))).stem.lower())
def main():
    assert not (OUT/'selection_manifest.json').exists(),'Selection is frozen; do not resample'
    inv=[json.loads(s) for s in (ROOT/'reports/ocr20_colab_20261112/final_sample/inventory.jsonl').read_text(encoding='utf-8').splitlines()]
    dev=read(ROOT/'reports/ocr_general_v150_20261112/selection_manifest.json')
    old=read(ROOT/'reports/ocr20_colab_20261112/final_sample/selected20.json')
    hashes=set(dev['excluded_sha256'])|{r['sha256'] for r in dev['selected']+old}
    hashes.update(read(ROOT/'reports/ocr20_L4_20261111/runner_v140/t4_reference.json')['source_sha256'].values())
    prior=[r for r in inv if r['sha256'] in hashes]
    ids={r['paper_id'] for r in prior};names={norm(r) for r in prior}
    def stratum(r):
        if r.get('sparse_text_pages'):return 'sparse_native_text'
        if r.get('invalid_encoding_pages'):return 'invalid_native_encoding'
        return 'tables_0_2' if r['table_caption_count']<=2 else 'tables_3_5' if r['table_caption_count']<=5 else 'tables_6_plus'
    groups=defaultdict(list)
    seen=set()
    for r in sorted(inv,key=lambda x:x['sha256']):
        if r['decision']!='保留' or r['sha256'] in hashes or r['paper_id'] in ids or norm(r) in names or norm(r) in seen:continue
        if r.get('inventory_error'):continue
        seen.add(norm(r));groups[stratum(r)].append(r)
    allocation={'tables_0_2':2,'tables_3_5':4,'tables_6_plus':2,'sparse_native_text':1,'invalid_native_encoding':1}
    rng=random.Random(202611120160);selected=[]
    for k,n in allocation.items():
        assert len(groups[k])>=n,(k,len(groups[k]))
        selected += [{**r,'sampling_stratum':k} for r in rng.sample(groups[k],n)]
    rng.shuffle(selected)
    pdfs=OUT/'input/pdfs';pdfs.mkdir(parents=True)
    for i,r in enumerate(selected,1):
        path=Path(r['path']);assert hashlib.sha256(path.read_bytes()).hexdigest()==r['sha256']
        r.update(code=f'N{i:03d}',pdf=f'pdfs/N{i:03d}.pdf')
        shutil.copyfile(path,pdfs/f'N{i:03d}.pdf')
    m={'version':'1.6.0','selected_at':datetime.now(timezone.utc).isoformat(),'seed':202611120160,
       'role':'new_paper_pre_frozen_evaluation_not_independent_accuracy_estimate','selected':selected,
       'max_papers':10,'allow_full_corpus':False,'excluded_sha256':sorted(hashes),
       'excluded_paper_ids':sorted(ids),'pool_strata':{k:len(v) for k,v in groups.items()},'allocation':allocation,
       'deduplication':['sha256','paper_id','normalized_filename_title'],
       'notes':['PDFs from existing screened retained library; not a new literature search.',
                'No DOI equivalence inferred; native-text anomaly cases deliberately oversampled.',
                'No tuning on these new outputs before first frozen run.']}
    for p in [OUT/'selection_manifest.json',OUT/'input/sample_manifest.json']:p.write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'papers':10,'pages':sum(r['pages'] for r in selected),'excluded_hashes':len(hashes),'bytes':sum(r['size'] for r in selected),'selected':[{k:r[k] for k in ['code','name','pages','sampling_stratum']} for r in selected]},ensure_ascii=False))
if __name__=='__main__':main()
