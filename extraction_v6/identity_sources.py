"""Read-only source identity: full PDF SHA256 is the only cross-system key."""
from collections import defaultdict
from pathlib import Path
import re
from .util import ROOT, RUN, read, sha256
from production_extraction.region_text import repair_table_regions

ARCHIVE = Path('D:/CA_meta_analysis/reports/OCR完整结果_2758篇_20261114')
POOL = ROOT / 'data/curated/production_1874_20261124/pool_registry.json'
INDEX = Path('D:/CA_meta_analysis/reports/gpt_remaining_figures_20261201/codex_subscription_20261201/UNIFIED_INDEX.json')
FACTS = ROOT / 'reports/pairing_ocr_20261205/intersections.json'

def records(data):
    if isinstance(data, list): return data
    for key in ('papers','records','items'):
        if isinstance(data.get(key), list): return data[key]
    raise ValueError('Unrecognized registry schema')

class IdentitySources:
    def __init__(self, figure_index=INDEX):
        self.inputs = {}; self.aliases = defaultdict(set); self.by_hash = defaultdict(lambda: {'aliases':set(),'pool':[],'archive':[],'figures':[],'replays':[]})
        self.pool = records(self.read(POOL)); self.catalog = records(self.read(ARCHIVE/'paper_catalog.json'))
        self.facts = self.read(FACTS)
        self.index = self.read(figure_index) if figure_index else {'papers':[]}
        for kind, rows, hashkey in (('pool',self.pool,'pdf_sha256'),('archive',self.catalog,'sha256')):
            for row in rows:
                h=row.get(hashkey)
                if not h: continue
                self.add(h,kind,row,[row.get(k) for k in ('paper_id','code','original_id','legacy_id')])
        # The audited figure identity mapping binds the index to full hashes,
        # independently rechecked against the archive/pool alias relations.
        fm={f['paper_id']:f for f in self.facts['figures']}
        for row in self.index['papers']:
            f=fm.get(row['paper_id'],{}); h=f.get('resolved_pdf_sha256')
            if not h: raise ValueError('Figure index has no full PDF identity: '+row['paper_id'])
            known=self.aliases.get(row['paper_id'],set())
            if known and h not in known: raise ValueError('Figure identity conflict')
            self.add(h,'figures',{**row,'category':f.get('category')},[row['paper_id'],*f.get('aliases',[])])
        for run in self.facts['table_runs']:
            for p in run['papers']:
                if p.get('pdf_sha256'):
                    self.add(p['pdf_sha256'],'replays',{**p,'run_path':run['run_path']},[p['paper_id']])
        for alias in self.facts['identity']['aliases']:
            for h in alias['sha256s']:
                self.aliases[alias['alias']].add(h);self.by_hash[h]['aliases'].add(alias['alias'])
    def read(self,path):
        path=Path(path); self.inputs[str(path.resolve())]=sha256(path); return read(path)
    def add(self,h,kind,row,aliases):
        if not re.fullmatch('[0-9a-f]{64}',h): raise ValueError('Full SHA256 required')
        self.by_hash[h][kind].append(row)
        for a in aliases:
            if isinstance(a,str) and a: self.aliases[a].add(h); self.by_hash[h]['aliases'].add(a)
    def resolve(self,item):
        if isinstance(item,str): item={'paper_id':item}
        alias=item.get('paper_id');h=item.get('pdf_sha256')
        known=self.aliases.get(alias,set())
        if h:
            if h not in self.by_hash or (known and h not in known): raise ValueError('Manifest identity conflict: '+str(alias))
        elif len(known)==1:h=next(iter(known))
        else:raise ValueError('Missing/ambiguous full PDF identity: '+str(alias))
        entry=self.by_hash[h]
        return {**item,'paper_id':alias or entry['pool'][0]['paper_id'],'pdf_sha256':h,
                'aliases':sorted(entry['aliases']),'identity':entry}
    def manifest(self,data):
        rows=records(data);result=[];seen=set()
        for item in rows:
            resolved=self.resolve(item)
            if resolved['pdf_sha256'] in seen:continue
            seen.add(resolved['pdf_sha256']);result.append(resolved)
        if not result:raise ValueError('Manifest must contain at least one paper')
        return result
    def bundle(self,paper):
        h=paper['pdf_sha256']; entry=paper['identity'];sources=[];assets=[];hashes={};gaps=[]
        archives=entry['archive']
        if not archives:return {'paper_id':paper['paper_id'],'pdf_sha256':h,'sources':[],'assets':[],'artifact_hashes':{},'source_gaps':['archive_missing']}
        archive=archives[0];folder=ARCHIVE/archive['directory'];pdf=folder/'source.pdf'
        if pdf.exists():
            actual=sha256(pdf)
            if actual!=h: raise ValueError('Archive PDF identity mismatch')
            hashes[str(pdf)]=actual
        native=ARCHIVE/archive['native_text']
        if native.exists():
            packet=self.read(native); hashes[str(native)]=self.inputs[str(native.resolve())]
            for s in packet.get('sources',[]):sources.append({**s,'kind':s.get('kind','native_pdf_text'),'artifact_path':str(native)})
        else:gaps.append('native_text_missing')
        base=ARCHIVE/archive['result'];targets=sorted(base.rglob('targets.json'),key=lambda p:(len(p.parts),str(p)))
        if targets:
            t=self.read(targets[0]);hashes[str(targets[0])]=self.inputs[str(targets[0].resolve())]
            for a in t.get('targets',[])+t.get('figures',[]):
                if a.get('kind','table')!='table':continue
                from .ocr_reuse import table_file,table_guard
                html=table_file(base,a['id'])
                asset={'region_id':a['id'],'kind':'table','physical_page':a['pdf_page'],'source_bbox_points':a.get('source_bbox_points'),
                       'native_region_text':a.get('native_region_text',''),'archive_flags':a.get('localization_flags',[])}
                if html:
                    markup=html.read_text(encoding='utf8');hashes[str(html)]=sha256(html)
                    asset.update(html_path=str(html),validation_warnings=table_guard(markup,asset['native_region_text'],html.parent))
                    sources.append({'source_id':'table_'+a['id'],'physical_page':a['pdf_page'],'kind':'archived_v190_table','text':markup,'artifact_path':str(html)})
                else:asset['validation_warnings']=['archived_structured_table_missing']
                assets.append(asset)
        else:gaps.append('targets_missing')
        self.inputs.update(hashes)
        bundle = {'paper_id':paper['paper_id'],'pdf_sha256':h,'pdf_path':str(pdf),'sources':sources,'assets':assets,'artifact_hashes':hashes,
                'source_gaps':gaps,'aliases':paper['aliases'],'screening_decision':entry['pool'][0].get('decision',{}) if entry['pool'] else {},
                'ocr_rerun':False,'source_accuracy_verified':False,'analysis_ready':False}
        repair_table_regions(bundle)
        return bundle
