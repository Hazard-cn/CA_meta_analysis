"""Four local paper sessions. Persist source-bound API receipts and freeze before extraction."""
from __future__ import annotations
import argparse,base64,csv,hashlib,json,math,os,re,sys,time,uuid
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path
import fitz
from openai import OpenAI

ROOT=Path(__file__).resolve().parents[2]
CFG=json.loads((ROOT/'config/windows_extraction.json').read_text('utf8'))
SCHEMA=json.loads((ROOT/CFG['schema']).read_text('utf8'))
SCOPE=(ROOT/CFG['scope']).read_text('utf8')
BOOK=ROOT/'reports/cc_v31_repair_20261117/package'
sys.path.insert(0,str(ROOT/'reports/a9506_effort_20261119'))
from read_figures import standard_cost,PRICES

def read(path):return json.loads(path.read_text('utf-8-sig'))
def save(path,value):
    tmp=path.with_name(path.name+'.'+str(uuid.uuid4())+'.next')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    for attempt in range(40):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt==39:raise
            time.sleep(min(.03*(attempt+1),.4))
def packed(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'))
def digest(data):return hashlib.sha256(data).hexdigest()
def to64(data):return base64.b64encode(data).decode('ascii')

def call(client,work,stage,prompt,attachments,fulltext_settings=None):
    log=work/'receipts';log.mkdir(exist_ok=True)
    file=log/(stage+'.json')
    sig=digest(packed([prompt,[(a['type'],digest(packed(a).encode())) for a in attachments]]).encode())
    if stage.startswith(('figures','repair')):
        model,effort=CFG['figure_model'],CFG['figure_reasoning_effort']
    else:
        model,effort=fulltext_settings
    if file.exists():
        old=read(file)
        if old['input_digest']!=sig:raise ValueError(stage+' input differs from frozen request')
        if (old['model'],old['effort'])!=(model,effort):raise ValueError(stage+' model or effort differs from the existing receipt')
        if old.get('status')=='completed':return json.loads(old['text'])
        raise RuntimeError(stage+' has an unfinished request receipt')
    receipt=dict(request_token=str(uuid.uuid4()),paper_id=work.name,stage=stage,input_digest=sig,start=time.time(),model=model,effort=effort,status='sending')
    save(file,receipt)
    try:
        if model==CFG.get('text_model'):
            from deepseek_text import read_text
            receipt.update(read_text(prompt,attachments,receipt))
            if receipt['status']!='completed':raise ValueError('Incomplete '+stage)
            return json.loads(receipt['text'])
        response=client.responses.create(model=model,reasoning={'effort':effort},service_tier='default',store=False,tools=[],
            text={'format':{'type':'json_object'}},max_output_tokens=64000,
            input=[{'role':'user','content':[{'type':'input_text','text':prompt},*attachments]}],
            extra_headers={'X-Client-Request-Id':receipt['request_token']})
        usage=response.usage.model_dump() if response.usage else None
        receipt.update(response_id=response.id,request_id=response._request_id,returned_model=response.model,
                       service_tier=response.service_tier,status=response.status,usage=usage,text=response.output_text,
                       cost_usd=standard_cost(model,usage) if usage and model in PRICES and usage['input_tokens']<272000 else None)
    except Exception as e:
        receipt.update(status='request_error',error_type=type(e).__name__,http_status=getattr(e,'status_code',None),
                       api_error_code=getattr(e,'code',None),request_id=getattr(e,'request_id',None))
        raise
    finally:
        receipt.update(end=time.time(),seconds=time.time()-receipt['start']);save(file,receipt)
    if response.status!='completed':raise ValueError('Incomplete '+stage)
    return json.loads(response.output_text)

def render(doc,pg,box=None,dpi=160):
    page=doc[pg-1];r=page.rect
    if box:
        x0,y0,x1,y1=map(float,box)
        if not (0<=x0<x1<=1 and 0<=y0<y1<=1):raise ValueError('Invalid source region')
        r=fitz.Rect(r.x0+r.width*x0,r.y0+r.height*y0,r.x0+r.width*x1,r.y0+r.height*y1)
    pix=page.get_pixmap(matrix=fitz.Matrix(dpi/72,dpi/72),clip=r,alpha=False)
    return {'type':'input_image','image_url':'data:image/png;base64,'+to64(pix.tobytes('png')),'detail':'high'}

def expand(inv,n):
    assets={};items=[]
    for a in inv['assets']:
        key=a['key'];page=a['page']
        if key in assets or not isinstance(page,int) or not 1<=page<=n:raise ValueError('asset id or physical page')
        assets[key]=a
        for g_i,g in enumerate(a.get('groups',[])):
            for s_i,s in enumerate(g['series']):
                for t_i,t in enumerate(g['positions']):
                    items.append(dict(id=f'{key}.{g_i+1}.{s_i+1}.{t_i+1}',asset=key,page=page,kind=a['kind'],panel=g['panel'],
                        outcome=g['outcome'],unit=g['unit'],error=g['error'],series=s,position=t))
    return assets,items

INVENTORY="""Inspect every physical page of the original field-trial PDF. Create a frozen inventory before reading any numbers. Return JSON {pages:[{page,coverage}],assets:[{key,page,kind,locator,caption,disposition,reason,groups:[]}]}. kind is figure, table or text. Enumerate ALL figures and tables incl outside-scope; give precise printed reference and source caption. Include quantitative text-only target results. For each in-scope panel/table block enumerate every numerical position using compact grids {panel,outcome,unit,error,series:[strings],positions:[strings]}. Each actual series x position is one observation. Use separate grids for irregular combinations, ensure no invention. Include all original treatments, disambiguate mixed factors and marginal means; retain year, site, soil layer, seasonal stage, timing, crop and basis in descriptive strings. For dense time-series give separate dates not one aggregate. For error use SD, SE, 2SE, CI, LSD, SED, untyped, not_reported, or an explicit component-specific qualification with caption evidence. A name cannot be reused as an asset key. Do not report numerical readings yet. Source family, original methods, scope and provenance take priority. No references from outside this paper. Project scope follows.\n"""
DESIGN="""Read the full paper, all original tables, text, and figures. Return JSON keyed by the five named core tables. Use arrays of objects keyed by the exact column names below; omit empty properties. Retain the paper's full design, individual experiments/sites, treatment arms and eligible comparison keys, all nonfigure target arm observations, independent n only with evidence, reported uncertainty, labels, units, repeated designs, plot hierarchy, dates, and exact source positions. One arm observation per treatment x outcome x site x crop x year x time x layer; preserve marginal means in separately labelled arms. Preserve unsupported comparisons as limitations; give null for unavailable values. No effect estimates. Do not transcribe graph-only numbers in this stage. Include BOTH design arms AND separate marginal/seasonal arms if needed for the subsequent graph observations. Use our paper_id exactly. Give each experiment, arm, comparison, observation a unique id. Also return coverage as array of per-page or asset-specific explanations. Extract every in-scope quantitative source in text and tables, including auxiliary fields and table notes. Distinguish field observations from site baseline and lab incubations. No prior references. For compactness the arm_observations table may instead use {columns:[actual names],rows:[arrays with those fields]}. Schema:\n"""
GRAPH="""Read the target figures together with their original captions and the supplied frozen items. Numbers must come from the supplied figure images. Return JSON {rows:[...],notes:[...]}. For every item ID return a compact array in this order:
[id, arm_id, mean, uncertainty_magnitude, error_type, mean_status, error_status, near_zero_or_ambiguous_mean, ambiguous_error, source_locator, zoom_box].
The two values are numbers or null. Status is read, visually_uncertain, not_reported, not_applicable, or attribution_uncertain. Use null when no defensible reading. The two flags are JSON booleans. Follow printed signs, facets, units, depths and periods. Near zero includes within about two source pixels of the zero line where sign may change. Error magnitude is distance from mean to cap in original units, use SD/SE only when the original source identifies the type and owner. A doubled error bar, CI, SED, or LSD must retain its original definition. Return a normalized [left,top,right,bottom] crop in original full-page coordinates (0..1, top-left origin) which contains the uncertain position or subpanel and its axes. Include a tight panel crop even for easy positions. Provide actual labels in source_locator. Never pool, infer n from subsamples or convert observations. Use existing arm IDs or null if identity is uncertain.\n"""

def tables(output):
    tables={}
    for name,columns in SCHEMA.items():
        data=output.get(name,[])
        if isinstance(data,dict):data=[dict(zip(data['columns'],r,strict=True)) for r in data['rows']]
        if not isinstance(data,list) or any(not isinstance(r,dict) for r in data):raise ValueError('table shape '+name)
        tables[name]=data
    return tables

def safe_number(value):return type(value) in (float,int) and math.isfinite(value)
def figure_row(q,row):
    if len(row)!=11:raise ValueError('figure row shape')
    return dict(zip(('id','arm','mean','error_value','error_type','mean_status','error_status','mean_flag','error_flag','locator','box'),row))
def problems(q,r):
    result=[]
    for field,status,flag in [('mean','mean_status','mean_flag'),('error_value','error_status','error_flag')]:
        if field=='error_value' and str(q['error']).lower() in ('not_reported','not_applicable','none') and r.get(status) in ('not_reported','not_applicable') and r.get(field) is None:continue
        if field=='error_value' and q['error'] in ('SD','SE') and r.get('error_type')!=q['error']:result.append(field);continue
        if r.get(status) in ('not_reported','not_applicable') and field=='error_value' and q['error'] not in ('SD','SE','2SE','CI','LSD','SED'):continue
        if not safe_number(r.get(field)) or r.get(status)!='read' or r.get(flag) or (field=='mean' and r.get(field)==0) or (field=='error_value' and r.get(field,0)<0):result.append(field)
    return result

def save_core(work,docs):
    dest=work/'five_tables';dest.mkdir(exist_ok=True)
    for name,columns in SCHEMA.items():
        with (dest/(name+'.csv')).open('w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore');writer.writeheader()
            for row in docs[name]:writer.writerow({k:packed(v) if isinstance(v,(list,dict)) else v for k,v in row.items()})

def paper(client,root,p,fulltext_settings,*,external_text=None,visual_inventory=None):
    work=root/'papers'/p['paper_id'];work.mkdir(parents=True,exist_ok=True)
    raw=Path(p['source_pdf']).read_bytes()
    if digest(raw)!=p['pdf_sha256']:raise ValueError('Original PDF identity changed')
    file={'type':'input_file','filename':p['paper_id']+'.pdf','file_data':'data:application/pdf;base64,'+to64(raw)}
    ident='\nPaper ID '+p['paper_id']+'. Physical PDF page numbers start at one. '
    sources=[file]
    mixed=fulltext_settings[0]==CFG.get('text_model')
    if external_text:
        ident+=' Original PDF SHA256 '+p['pdf_sha256']+'. Text source: Mac Paddle OCR. Do not estimate graph values from text.'
    elif mixed:
        with fitz.open(stream=raw,filetype='pdf') as pdf:
            source_pages=[pg.get_text(sort=True) for pg in pdf]
        if not all(t.strip() for t in source_pages):
            raise ValueError('A physical page lacks a text layer; populate a validated local OCR source before text extraction')
        sources=[{'type':'input_text','text':'\n'.join(f'[PDF {n}]\n{t}' for n,t in enumerate(source_pages,1))}]
        ident+=' Original PDF SHA256 '+p['pdf_sha256']+'. Do not estimate any numerical graph readings from text.'
    def text_stage(stage,prompt):
        if external_text:return external_text(work,p,stage,prompt)
        return call(client,work,stage,prompt,sources,fulltext_settings)
    if (work/'done.json').exists():
        result=read(work/'done.json')
        if not (work/'receipts/inventory.json').exists():raise ValueError('Completed paper is missing its identity receipt')
        text_stage('inventory',INVENTORY+SCOPE+ident)
        for receipt_path in (work/'receipts').glob('*.json'):
            receipt=read(receipt_path)
            expected=(CFG['figure_model'],CFG['figure_reasoning_effort']) if receipt['stage'].startswith(('figures','repair')) else fulltext_settings
            if (receipt['model'],receipt['effort'])!=tuple(expected):raise ValueError('Completed paper model or effort differs from its receipt')
        if not (work/'scientific_validation.json').exists():
            from delivery import deliver
            deliver(work,p)
        return result
    if not (work/'start.json').exists():save(work/'start.json',dict(epoch=time.time(),pid=os.getpid()))
    inv=text_stage('inventory',INVENTORY+SCOPE+ident)
    if visual_inventory is not None:
        save(work/'text_inventory.json',inv)
        inv=dict(inv,assets=[a for a in inv['assets'] if a['kind']!='figure']+visual_inventory['assets'])
    elif mixed:
        outline=[a for a in inv['assets'] if a['kind']=='figure']
        # A caption-only inventory cannot reliably identify all series, panels and whisker owners.
        check=call(client,work,'figures_inventory',
            INVENTORY+SCOPE+ident+' Inspect original PDF figures only. Output all figure assets and their groups. Preserve existing keys where applicable. '
            +'Check original graphical axes and legends; do not extract numeric readings yet. Text inventory candidates: '+packed(outline),[file])
        if not isinstance(check.get('assets'),list) or any(a.get('kind')!='figure' for a in check['assets']):
            raise ValueError('Unusable original figure inventory')
        if {a['key'] for a in outline}-{a['key'] for a in check['assets']}:
            raise ValueError('Figure review left a caption unmatched')
        inv=dict(inv,assets=[a for a in inv['assets'] if a['kind']!='figure']+check['assets'])
    assets,items=expand(inv,p['pages']);save(work/'frozen_inventory.json',inv);save(work/'frozen_fields.json',items)
    design=text_stage('fulltext',DESIGN+packed(SCHEMA)+'\nProject scope '+SCOPE+ident+'\nFrozen source inventory: '+packed(inv))
    docs=tables(design);save(work/'fulltext_output.json',design)
    qs={q['id']:q for q in items if q['kind']=='figure'}
    pages=sorted({q['page'] for q in qs.values()})
    page_info=[dict(key=k,page=a['page'],locator=a['locator'],caption=a['caption']) for k,a in assets.items() if a['kind']=='figure' and a.get('groups')]
    arms=[{k:r.get(k) for k in ('arm_id','experiment_id','arm_label_reported','arm_notes')} for r in docs['treatment_arms']]
    with fitz.open(stream=raw,filetype='pdf') as doc:
        labels='\nPage images in this order: '+packed(pages)+'\nCaptions: '+packed(page_info)+'\nArms: '+packed(arms)+'\nFrozen questions: '
        if external_text:
            rows=[]
            number=0
            for pg in pages:
                questions=[q for q in qs.values() if q['page']==pg]
                page_labels='\nOriginal physical page: '+str(pg)+'\nCaptions: '+packed([a for a in page_info if a['page']==pg])+'\nArms: '+packed(arms)+'\nFrozen questions: '
                source=[render(doc,pg)]
                for i in range(0,len(questions),36):
                    number+=1
                    part=call(client,work,f'figures_{number:03d}',GRAPH+ident+page_labels+packed(questions[i:i+36]),source)
                    rows.extend(part['rows'])
            ans={'rows':rows}
        else:
            ans=call(client,work,'figures',GRAPH+ident+labels+packed(list(qs.values())),[render(doc,pg) for pg in pages]) if qs else {'rows':[]}
        first={}
        for row in ans['rows']:
            if row[0] not in qs or row[0] in first:continue
            first[row[0]]=figure_row(qs[row[0]],row)
        save(work/'first_figures.json',first)
        final={k:dict(v) for k,v in first.items()};retry=[]
        for k,q in qs.items():
            r=first.get(k,{})
            for field in problems(q,r):retry.append((k,field))
        save(work/'retry_targets.json',retry)
        batches={}
        for k,field in retry:batches.setdefault(qs[k]['asset'],[]).append((k,field))
        packets=[(a,ts[i:i+24]) for a,ts in batches.items() for i in range(0,len(ts),24)] if external_text else batches.items()
        for number,(asset,targets) in enumerate(packets,1):
            boxes=[];requests=[]
            from figure_bounds import locate
            source_region=locate(doc[assets[asset]['page']-1],assets[asset])
            for k,field in targets:
                q=qs[k];r=first.get(k,{});box=r.get('box')
                if not (isinstance(box,list) and len(box)==4 and all(safe_number(x) and 0<=x<=1 for x in box) and box[0]<box[2] and box[1]<box[3]):
                    peer=next((v.get('box') for j,v in first.items() if j in qs and qs[j]['asset']==asset and qs[j]['panel']==q['panel'] and v.get('box')),None)
                    box=peer
                if not box:box=source_region
                if not box:continue
                box=tuple(max(0,min(1,round(v,3))) for v in box)
                if box not in boxes:boxes.append(box)
                requests.append(dict(item=q,field=field,crop=boxes.index(box)+1))
            if not requests:continue
            material=[render(doc,assets[asset]['page'],box,240) for box in boxes]
            prompt='Same paper and frozen inventory. Inspect only indicated zoomed source fields. Return JSON {patches:[[id,field,value,error_type,status,source_note],...]}. Retain null for sign/ownership/identity that cannot be read; numeric status must be read. Include only requested fields. Actual crop numbers start at 1. Caption: '+str(assets[asset]['caption'])+'\n'+packed(requests)
            if source_region and tuple(round(v,3) for v in source_region) not in boxes:
                material.append(render(doc,assets[asset]['page'],source_region,160))
                prompt+=' The final image is the same original figure including its legend and axes. Use it to identify series and scale for the requested zoom fields.'
            patch=call(client,work,f'repair_{number:03d}',ident+prompt,material)
            for k,field,value,typ,status,note in patch.get('patches',[]):
                if (k,field) not in targets or status!='read' or not safe_number(value):continue
                if field=='error_value' and (value<0 or qs[k]['error'] in ('SD','SE') and typ!=qs[k]['error']):continue
                r=final.setdefault(k,dict(id=k))
                r[field]=value;r['mean_status' if field=='mean' else 'error_status']='read'
                r['mean_flag' if field=='mean' else 'error_flag']=False;r[field+'_repair_source']=note
                if field=='error_value':r['error_type']=typ
    save(work/'final_figures.json',final)
    table_rows=docs['arm_observations'];known_arms={a['arm_id']:a for a in docs['treatment_arms'] if a.get('arm_id')}
    for k,q in qs.items():
        r=final.get(k,{});arm=known_arms.get(r.get('arm'),{})
        table_rows.append(dict(arm_observation_id=p['paper_id']+'_FIG_'+k,paper_id=p['paper_id'],experiment_id=arm.get('experiment_id'),arm_id=arm.get('arm_id'),
            outcome_name_reported=q['outcome'],unit_reported=q['unit'],mean_value=r.get('mean'),uncertainty_value=r.get('error_value'),
            uncertainty_type=r.get('error_type'),source_pdf_page=q['page'],table_figure_id=assets[q['asset']]['locator'],data_location_type='figure',
            source_row_or_text=r.get('locator'),row_context=q['series'],column_context=q['position'],extraction_method='figure digitization',
            human_verification_status='pending',extraction_notes=packed(dict(panel=q['panel'],pending=problems(q,r),source_uncertainty=q['error']))))
    save_core(work,docs)
    receipts=[read(f) for f in (work/'receipts').glob('*.json')]
    result=dict(paper_id=p['paper_id'],start=read(work/'start.json')['epoch'],end=time.time(),fig_items=len(qs),
                cost_usd=sum(r.get('cost_usd') or 0 for r in receipts),initial_retry_fields=len(retry),
                still_pending=sum(len(problems(q,final.get(k,{}))) for k,q in qs.items()),table_counts={k:len(v) for k,v in docs.items()},
                analysis_ready=False)
    save(work/'done.json',result)
    from delivery import deliver
    deliver(work,p)
    return result

def batch(directory,key):
    protocol=read(directory/'protocol.json')
    fulltext_settings=(protocol.get('model',CFG['text_model']),protocol.get('effort',CFG['text_effort']))
    jobs=sorted(protocol['papers'],key=lambda p:(-p['pages'],p['paper_id']))
    client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',timeout=1500,max_retries=0)
    try:
        with ThreadPoolExecutor(max_workers=CFG['parallel_papers']) as threads:
            futures={threads.submit(paper,client,directory,p,fulltext_settings):p['paper_id'] for p in jobs}
            for f in as_completed(futures):
                try:print(futures[f],f.result()['table_counts'],flush=True)
                except Exception as e:
                    p=directory/'papers'/futures[f];save(p/'failure.json',dict(error=type(e).__name__,detail=str(e)[:300] if isinstance(e,(ValueError,KeyError,RuntimeError)) else '',epoch=time.time()))
                    print(futures[f],type(e).__name__,flush=True)
    finally:client.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path);args=parser.parse_args()
    import getpass
    batch(args.directory,os.environ.get('OPENAI_API_KEY') or getpass.getpass('OpenAI project key: '))
