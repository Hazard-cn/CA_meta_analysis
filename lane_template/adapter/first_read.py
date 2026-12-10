"""Calibrated panel reads on the physical PDF, shared by the initial extraction and regression."""
from collections import defaultdict
from pathlib import Path
from itertools import product
import hashlib
import json
import math
import re
import time
import fitz

WHEAT="5c4695c29fec5dfa3d15455cb63bcd0f373d10d0a57217f32136dcc7d6aea5c2"


def segments(page):
    horizontal=[];vertical=[]
    for shape in page.get_drawings():
        for part in shape["items"]:
            if part[0]=="l":
                ends=[(part[1],part[2])]
            elif part[0]=="re":
                rect=part[1]
                ends=[(rect.tl,rect.tr),(rect.bl,rect.br),(rect.tl,rect.bl),(rect.tr,rect.br)]
            else:continue
            for a,b in ends:
                if abs(a.y-b.y)<.025 and abs(a.x-b.x)>.2:
                    horizontal.append((min(a.x,b.x),max(a.x,b.x),(a.y+b.y)/2))
                elif abs(a.x-b.x)<.025 and abs(a.y-b.y)>.15:
                    vertical.append(((a.x+b.x)/2,min(a.y,b.y),max(a.y,b.y)))
    return horizontal,vertical


def positions(geometry,box):
    xs,ys=geometry;left,top,right,bottom=box
    stems=defaultdict(list)
    for x,y1,y2 in ys:
        if left<x<right and top<y1<y2<bottom:
            stems[round(x,1)].append((y1,y2))
    result=[]
    for x,spans in sorted(stems.items()):
        caps=[y for a,b,y in xs if top<y<bottom and .6<b-a<12 and a<x<b and abs((a+b)/2-x)<.8]
        capped=lambda y:any(abs(v-y)<.12 for v in caps)
        candidates=set()
        for upper,mid in spans:
            for mid2,lower in spans:
                if abs(mid-mid2)>.07 or not capped(upper) or not capped(lower):continue
                if abs((mid-upper)-(lower-mid))>max(.6,.15*(lower-upper)):continue
                candidates.add((round(mid,2),round(upper,2),round(lower,2)))
            # A single continuous stem across a bar also needs an independently drawn bar top.
            if capped(upper) and capped(mid):
                ctr=(upper+mid)/2
                tops=[y for a,b,y in xs if a<x<b and (b-a)>2 and abs(y-ctr)<.15]
                if tops:candidates.add((round(tops[0],2),round(upper,2),round(mid,2)))
        if len(candidates)==1:result.append((x,*candidates.pop()))
    return result


def wheat_panels(inv):
    items=[i for i in inv['items'] if i['asset_id']=='p004_figure2']
    lookup={(i['dims']['year'],i['dims']['treatment']):i['id'] for i in items}
    years=['2016','2017','2018']
    upper=[(y,t) for ts in [('NT','CT'),('I2','I1'),('N3','N2','N1')] for y,t in product(years,ts)]
    lower=[(y,' '.join(t)) for y in years for t in product(('NT','CT'),('I2','I1'),('N3','N2','N1'))]
    if set(lookup)!=set(upper+lower) or len(items)!=57:return []
    return [dict(page=4,asset_id='p004_figure2',ids=[lookup[k] for k in keys],unit='kg ha-1',error='SE',box=box,ticks=ticks)
      for keys,box,ticks in [(lower,[115,532,508,603],[[651.529,0],[526.97,10000]]),(upper,[115,423,508,467],[[502.561,0],[419.364,10000]])]]


def tick_check(page,panel):
    # Bind numeric calibration to actual printed words near the panel's own y axis.
    left,top,right,bottom=map(float,panel['box'])
    ticks=panel['ticks']
    if len(ticks)!=2:return False
    words=page.get_text("words")
    for y,v in ticks:
        matches=[]
        for w in words:
            try:n=float(w[4].replace(',','').replace('−','-'))
            except ValueError:continue
            if abs(n-v)<1e-7 and left-55<w[2]<left+3 and abs((w[1]+w[3])/2-y)<2:matches.append(w)
        if not matches:return False
    return True


def measure(pdf,inv,selected=None):
    actual=hashlib.sha256(Path(pdf).read_bytes()).hexdigest()
    if actual!=inv['pdf_sha256']:raise ValueError("Source PDF changed")
    known=actual==WHEAT
    panels=wheat_panels(inv) if known else inv.get('figure_panels',[])
    specs={i['id']:i for i in inv['items']};assets={a['id']:a for a in inv['assets']}
    changes={};issues=[];cache={}
    with fitz.open(pdf) as doc:
        for panel in panels:
            try:
                ids=panel['ids'];aid=panel['asset_id'];pno=panel['page'];unit=panel['unit'];err=panel['error']
                if assets[aid]['page']!=pno or not ids or len(ids)!=len(set(ids)) or err not in ('SD','SE'):raise ValueError('panel identity')
                if any(specs[k]['unit']!=unit or specs[k]['asset_id']!=aid or not {'mean',err}<=set(specs[k]['fields']) for k in ids):raise ValueError('position, unit or error binding')
                page=doc[pno-1]
                if not known:
                    if not tick_check(page,panel):raise ValueError('unverified axis')
                    quote=' '.join(panel.get('error_quote','').lower().split())
                    page_text=' '.join(page.get_text().lower().split())
                    if len(quote)<12 or quote not in page_text or ('standard error' if err=='SE' else 'standard deviation') not in quote:raise ValueError('unverified error definition')
                    if not panel.get('label_evidence'):raise ValueError('no treatment ordering evidence')
                if pno not in cache:cache[pno]=segments(page)
                points=positions(cache[pno],panel['box'])
                if len(points)!=len(ids):raise ValueError(f'{len(points)} unique centres for {len(ids)} positions')
                (y0,v0),(y1,v1)=panel['ticks'];scale=(v1-v0)/(y1-y0)
                if scale>=0 or not math.isfinite(scale):raise ValueError('vertical axis scale')
                staged={}
                for key,(x,mid,up,down) in zip(ids,points):
                    vals={'mean':v0+(mid-y0)*scale,err:abs(scale)*(down-up)/2}
                    ref=f'PDF p.{pno} {aid}, x={x:.2f}, mean y={mid:.2f}, caps={up:.2f},{down:.2f} PDF pt; axis {y0},{v0} to {y1},{v1}; {err}.'
                    vals={f:{'status':'digitized','value':round(v,5),'source_ref':ref} for f,v in vals.items() if selected is None or (key,f) in selected}
                    if vals:
                        if key in changes:raise ValueError('overlapping panel mapping')
                        staged[key]={c:specs[key][c] for c in ('asset_id','unit','dims')}|{'source_ref':ref,'values':vals}
                changes.update(staged)
            except (KeyError,ValueError,TypeError,IndexError,ZeroDivisionError) as exc:
                issues.append(str(exc))
    return changes,issues


def hints(pdf):
    """Expose unlabelled measured symbols and nearby printed axis labels before inventory freeze."""
    out={}
    with fitz.open(pdf) as doc:
        for page in doc:
            if not re.search(r'(?im)^\s*fig(?:ure)?\.?\s*\d',page.get_text()):continue
            pts=positions(segments(page),[-1,-1,page.rect.width+1,page.rect.height+1])
            if not pts:continue
            words=[[round(w[0],1),round((w[1]+w[3])/2,1),w[4]] for w in page.get_text('words')
                   if len(w[4])<=10]
            out[str(page.number+1)]={'x_mean_top_bottom':pts,'short_labels_x_y_text':words}
    return out


def on_freeze(root,state,pid,inv):
    from item_gate import save
    out=state/'first_read.json'
    if out.exists():return
    start=time.time();rows,issues=measure(root/'inputs/pdfs'/(pid+'.pdf'),inv)
    save(out,dict(paper_id=pid,pdf_sha256=inv['pdf_sha256'],items=rows,held=issues,started=start,ended=time.time()))


def combine(doc,inv,state):
    path=state/'first_read.json'
    if not path.exists():return doc
    evidence=json.loads(path.read_text());assert evidence['pdf_sha256']==inv['pdf_sha256']
    for k,row in evidence['items'].items():
        old=doc['items'].setdefault(k,{key:v for key,v in row.items() if key!='values'})
        if any(old.get(f)!=row[f] for f in ('asset_id','unit','dims')):continue
        old.setdefault('values',{}).update(row['values'])
    return doc
