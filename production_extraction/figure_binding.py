"""Caption-to-archived-region binding from PDF text geometry; never OCR."""
import re,copy,math
import fitz

def figure_number(text):
    m=re.search(r'\bFig(?:ure)?\.?\s*(\d+)\b',str(text),re.I)
    return int(m.group(1)) if m else None

def nearby_bindings(bundle,page):
    results=[]
    with fitz.open(bundle['pdf_path']) as doc:
        for p in {max(1,page-1),page,page+1}:
            if p>len(doc):continue
            captions=[]
            for b in doc[p-1].get_text('blocks'):
                if re.match(r'^\s*Fig(?:ure)?\.?\s*\d+\s*[.:]',b[4],re.I):captions.append((fitz.Rect(b[:4]),b[4],figure_number(b[4])))
            for asset in bundle['assets']:
                if asset['kind']!='figure' or asset['physical_page']!=p or not asset.get('source_bbox_points'):continue
                box=fitz.Rect(asset['source_bbox_points']);scores=[]
                for cap,text,number in captions:
                    overlap=max(0,min(box.x1,cap.x1)-max(box.x0,cap.x0))/max(1,min(box.width,cap.width))
                    below=cap.y0-box.y1;above=box.y0-cap.y1
                    gap=below if -6<=below<=90 else above+25 if -6<=above<=65 else math.inf
                    if overlap>=.5 and math.isfinite(gap):scores.append((gap+(1-overlap)*20,number,text,list(cap)))
                scores.sort()
                if scores and not (len(scores)>1 and scores[1][0]-scores[0][0]<3 and scores[1][1]!=scores[0][1]):
                    score,number,text,cap=scores[0]
                    results.append({'asset':asset,'figure_number':number,'caption_text':text,'caption_bbox_points':cap,'score':score,'physical_page':p})
    return results

def mismatch_reported(data):
    text=' '.join(data.get('unresolved',[]))
    return bool(re.search(r'caption.*(?:but|mismatch|different|does not match)|image.*(?:shows|contains).*Fig|figure.*number.*(?:differ|mismatch)',text,re.I))

def rebind_candidate(job,bundle):
    expected=figure_number(job.get('table_figure_id'))
    hits=[x for x in nearby_bindings(bundle,job['physical_page']) if x['figure_number']==expected]
    if not hits:return None,{'status':'no_unique_native_caption_candidate','expected_figure':expected}
    distance=min(abs(x['physical_page']-job['physical_page']) for x in hits)
    hits=[x for x in hits if abs(x['physical_page']-job['physical_page'])==distance]
    if len({x['physical_page'] for x in hits})!=1:return None,{'status':'ambiguous_adjacent_page_candidates'}
    ids=sorted(x['asset']['region_id'] for x in hits)
    if ids==sorted(job['region_ids']):return None,{'status':'already_bound_to_native_caption'}
    audit={'status':'rebound_by_native_caption_geometry','expected_figure':expected,'original_region_ids':job['region_ids'],
           'new_region_ids':ids,'physical_page':hits[0]['physical_page'],'caption_evidence':[{k:x[k] for k in ('caption_text','caption_bbox_points','score')} for x in hits],
           'ocr_rerun':False,'maximum_visual_rebind_retries':1}
    return [x['asset'] for x in hits],audit

def rebound_job(job,bundle):
    from vision_batch import image_context
    assets,audit=rebind_candidate(job,bundle)
    if not assets:return None,audit
    new=copy.deepcopy(job);context=image_context(bundle,assets,job['job_id']+'_rebind')
    new.update(context,region_ids=audit['new_region_ids'],target_region_ids=audit['new_region_ids'],rebind_audit=audit,
               caption='\n'.join(dict.fromkeys(x['caption_text'] for x in audit['caption_evidence'])))
    return new,audit
