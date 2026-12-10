"""Caption-to-archived-region binding from PDF text geometry; never OCR."""
import re,copy,math
import fitz

def figure_number(text):
    m=re.search(r'\bFig(?:ure)?\.?\s*(\d+)\b',str(text).replace('_',' '),re.I)
    return int(m.group(1)) if m else None

def nearby_bindings(bundle,page):
    results=[]
    with fitz.open(bundle['pdf_path']) as doc:
        for p in {max(1,page-1),page,page+1}:
            if p>len(doc):continue
            captions=[]
            for b in doc[p-1].get_text('blocks'):
                if re.match(r'^\s*Fig(?:ure)?\.?\s*\d+\s*[.:]',b[4],re.I):captions.append((fitz.Rect(b[:4]),b[4],figure_number(b[4])))
            page_results=[]
            page_assets=[a for a in bundle['assets'] if a['kind']=='figure' and a['physical_page']==p and a.get('source_bbox_points')]
            for asset in page_assets:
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
                    page_results.append({'asset':asset,'figure_number':number,'caption_text':text,'caption_bbox_points':cap,'score':score,'physical_page':p,'binding_method':'nearest_native_caption'})
            # Multi-panel figures often have only the lowest panel near the
            # caption. Grow through aligned neighboring panels, never across
            # another printed figure caption or an already distinct owner.
            while True:
                bound={x['asset']['region_id']:x for x in page_results};added=[]
                for asset in page_assets:
                    if asset['region_id'] in bound:continue
                    box=fitz.Rect(asset['source_bbox_points']);neighbors=[]
                    for other in page_results:
                        ob=fitz.Rect(other['asset']['source_bbox_points'])
                        overlap=max(0,min(box.x1,ob.x1)-max(box.x0,ob.x0))/max(1,min(box.width,ob.width))
                        gap=max(box.y0,ob.y0)-min(box.y1,ob.y1)
                        between=any(min(box.y1,ob.y1)-2<cap.y0<max(box.y0,ob.y0)+2 for cap,_,_ in captions)
                        if overlap>=.75 and -5<=gap<=85 and not between:neighbors.append(other)
                    if neighbors and len({n['figure_number'] for n in neighbors})==1:
                        anchor=min(neighbors,key=lambda n:n['score']);added.append({**anchor,'asset':asset,'binding_method':'aligned_panel_chain_to_native_caption'})
                if not added:break
                page_results+=added
            results+=page_results
    return results

def reconcile_inventory(bundle,inventory):
    assets=copy.deepcopy(inventory['assets']);bindings={}
    for page in {a['physical_page'] for a in assets if a['kind']=='figure'}:
        for hit in nearby_bindings(bundle,page):bindings[hit['asset']['region_id']]=hit
    audits=[]
    for a in assets:
        hit=bindings.get(a['region_id'])
        if not hit:continue
        anchors=[x for x in inventory['assets'] if x['kind']=='figure' and x['physical_page']==hit['physical_page'] and figure_number(x.get('table_figure_id'))==hit['figure_number']]
        targets=[x for x in anchors if x['action']=='read_figure']
        original={k:a.get(k) for k in ('table_figure_id','action','caption')}
        a['table_figure_id']='Fig'+str(hit['figure_number']);a['caption']=hit['caption_text']
        if targets:
            a['action']='read_figure';a['target_outcomes']=sorted({v for x in targets for v in x['target_outcomes']})
            a['experiment_ids']=sorted({v for x in targets for v in x.get('experiment_ids',[])})
        sid=next((s['source_id'] for s in bundle['sources'] if s['physical_page']==a['physical_page'] and s['kind']=='native_pdf_text'),None)
        if sid:a['provenance']=[{'source_id':sid,'quote':hit['caption_text'],'location':'physical page '+str(a['physical_page'])+' native figure caption'}]
        audits.append(dict(region_id=a['region_id'],before=original,after={k:a.get(k) for k in original},binding_method=hit['binding_method'],caption_bbox_points=hit['caption_bbox_points']))
    return {**inventory,'assets':assets},audits

def mismatch_reported(data):
    text=' '.join(data.get('unresolved',[]))
    return bool(re.search(r'caption.*(?:but|mismatch|different|does not match)|image.*(?:shows|contains).*Fig|figure.*number.*(?:differ|mismatch)|(?:panel|plot).*(?:below|outside|cropped|not visible|image boundary)',text,re.I))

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
