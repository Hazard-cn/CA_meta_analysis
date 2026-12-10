"""Build a bounded six-region experiment from immutable v140 evidence.

Geometry profiles are visually reviewed for these six source hashes only.
They contain no numeric answers. Source glyphs remain an independent reference,
never an OCR prompt. Native text is used only when visibly drawn and unambiguous.
"""
from pathlib import Path
from collections import Counter
from statistics import median
import hashlib, html, json, shutil, math
import fitz
from PIL import Image

ROOT=Path(__file__).resolve().parents[3]
OLD=ROOT/'reports/ocr20_L4_review_20261111/extracted'
OUT=ROOT/'reports/ocr6_L4_repair_v141'

def digest(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def save(p,x): Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')

PROFILES=[
 dict(paper='A5922',region='p03_table_01',x=[0,130,292,454,616,778,940,1102,1264,1426,1588,1750,1898],y=[0,41,71,95,119,143,167,191,215,239,263,287,311,335,359,383,407,431,455,479,511],sections=[1,4,8,12],groups=[[1,5],[5,9],[9,12]]),
 dict(paper='A7079',region='p03_table_01',x=[0,106,168,284,364,470,554,661,737,843,919,1026,1097,1203,1274,1380,1451,1557,1630,1740,1815,1903],y=[0,68,104,135,159,183,207,230,254,278,301,325,356,388,422],header_span=2,groups=[[1,7],[7,13],[13,19],[19,21]]),
 dict(paper='A7118',region='p06_table_01',x=[0,520,1040,1247],y=[0,51,88,112,136,172,230,266,290,314,350],panels=[[0,5],[5,10]]),
 dict(paper='A5784',region='p05_table_01',x=[0,230,314,398,480,564,648,731,815,888,962,1046,1130,1220,1299,1379,1458,1533,1604,1672,1754,1838,1912],y=[0,44,78,108,132,156,190],header_span=3,groups=[[1,7],[7,13],[13,19],[19,22]]),
 dict(paper='A5922',region='p08_table_01',x=[0,155,317,479,641,803,965,1127,1289,1451,1613,1775,1914],y=[0,43,73,97,121,145,169,193,217,241,265,289,313,337,361,385,409,433,457,481,512],sections=[1,4,8,12],groups=[[1,5],[5,9],[9,12]]),
 dict(paper='A5922',region='p08_table_02',x=[0,214,437,660,883,1106,1329,1552,1775,1910],y=[0,43,73,97,121,145,169,193,217,241,265,289,313,337,361,385,409,433,457,481,510],sections=[1,4,8,12],groups=[[1,5],[5,9]]),
]

def glyphs(pdf,target):
    """Map visible glyphs from unrotated PDF points to the reviewed crop grid."""
    with fitz.open(pdf) as doc:
        page=doc[target['pdf_page']-1];box=fitz.Rect(target['source_bbox_points'])
        scale=200/72;rotation=target['orientation']['rotation_clockwise']
        trace=[(c[2][0],c[2][1]) for s in page.get_texttrace() if s['type'] in (0,1) and s.get('opacity',0)>=.9 for c in s['chars']]
        def point(p):
            p=fitz.Point(p)*page.rotation_matrix;x=(p.x-box.x0)*scale;y=(p.y-box.y0)*scale
            if rotation==90:return [box.height*scale-y,x]
            if rotation==180:return [box.width*scale-x,box.height*scale-y]
            if rotation==270:return [y,box.width*scale-x]
            return [x,y]
        result=[]
        for block in page.get_text('rawdict')['blocks']:
            for line in block.get('lines',[]):
                for span in line['spans']:
                    for ch in span['chars']:
                        if ch['c'].isspace() or span['size']<1:continue
                        if not fitz.Point(ch['origin'])*page.rotation_matrix in box:continue
                        if not any(abs(ch['origin'][0]-x)<.2 and abs(ch['origin'][1]-y)<.2 for x,y in trace):continue
                        rect=fitz.Rect(ch['bbox']);pts=[point(p) for p in [rect.tl,rect.tr,rect.bl,rect.br]]
                        bbox=[min(x for x,y in pts),min(y for x,y in pts),max(x for x,y in pts),max(y for x,y in pts)]
                        result.append(dict(char=ch['c'],bbox=bbox,origin=point(ch['origin']),size=span['size'],font=span['font'],pdf_bbox=list(rect),visible=True))
        return result

def source_cell(gs,box):
    chars=[g for g in gs if box[0]<=(g['bbox'][0]+g['bbox'][2])/2<box[2] and box[1]<=(g['bbox'][1]+g['bbox'][3])/2<box[3]]
    if not chars:return {'html':'','text':'','glyphs':[],'source_status':'blank_requires_pixel_review'}
    # Short labels such as P35 and a46a may contain as many small glyphs as
    # full-size glyphs. The modal size would mistake the markers for the base.
    base=max(g['size'] for g in chars)
    bases=[g for g in chars if g['size']>=base*.92]
    # Baselines of full-size glyphs keep genuinely multiline headers separate.
    ys=[]
    for g in sorted(bases,key=lambda g:g['origin'][1]):
        if not ys or abs(g['origin'][1]-ys[-1])>base*.65:ys.append(g['origin'][1])
    if not ys:ys=[median(g['origin'][1] for g in chars)]
    lines=[]
    for y in ys:
        row=sorted([g for g in chars if min(ys,key=lambda z:abs(z-g['origin'][1]))==y],key=lambda g:g['bbox'][0])
        fragments=[];prev=None
        for g in row:
            if prev and g['bbox'][0]-prev['bbox'][2]>base*.7:fragments.append(' ')
            val=html.escape(g['char']);delta=g['origin'][1]-y
            if g['size']<base*.92 and delta<-base*.22:val='<sup>'+val+'</sup>'
            elif g['size']<base*.92 and delta>base*.16:val='<sub>'+val+'</sub>'
            fragments.append(val);prev=g
        lines.append(''.join(fragments))
    value='<br>'.join(lines)
    from bs4 import BeautifulSoup
    text=BeautifulSoup(value,'html.parser').get_text(' ',strip=True)
    return dict(html=value,text=text,glyphs=chars,source_status='visible_native_glyphs',unsupported_codepoints=[ord(g['char']) for g in chars if ord(g['char'])<32 or g['char']=='\ufffd'])

def grid(profile,gs):
    xs,ys=profile['x'],profile['y'];cells=[]
    for ri in range(len(ys)-1):
        for ci in range(len(xs)-1):
            cs=rs=1
            if ri in profile.get('sections',[]):
                if ci:continue
                cs=len(xs)-1
            elif profile.get('header_span'):
                span=profile['header_span']
                if ri==0:
                    if ci==0:rs=2
                    elif (ci-1)%span:continue
                    else:cs=span
                elif ri==1 and ci==0:continue
            box=[xs[ci],ys[ri],xs[ci+cs],ys[ri+rs]]
            cells.append(dict(row=ri,column=ci,rowspan=rs,colspan=cs,bbox_crop200=box,**source_cell(gs,box)))
    return {'rows':len(ys)-1,'columns':len(xs)-1,'cells':cells}

def html_grid(g):
    rows=[]
    for ri in range(g['rows']):
        row=''.join(f'<td data-cell="r{ri}c{c["column"]}" rowspan="{c["rowspan"]}" colspan="{c["colspan"]}">{c["html"]}</td>' for c in g['cells'] if c['row']==ri)
        rows.append('<tr>'+row+'</tr>')
    return '<table>'+''.join(rows)+'</table>'

def main():
    OUT.mkdir(parents=True,exist_ok=True);bundle=OUT/'input_bundle';bundle.mkdir(exist_ok=True)
    records=[]
    for profile in PROFILES:
        paper,region=profile['paper'],profile['region'];key=paper+'_'+region
        dest=bundle/key;dest.mkdir(exist_ok=True)
        manifest=json.loads((OLD/paper/'targets.json').read_text(encoding='utf-8'))
        target=next(t for t in manifest['targets'] if t['id']==region)
        pdf=OLD/paper/'source.pdf';assert digest(pdf)==manifest['source_sha256']
        crop=OLD/paper/f'page_{target["pdf_page"]:02d}'/f'{region}_crop.png'
        shutil.copyfile(crop,dest/'original_200dpi.png')
        g=grid(profile,glyphs(pdf,target))
        if paper=='A5784':
            # These source-only header transcriptions repair this PDF's visibly
            # broken ToUnicode map. They are not supplied to the OCR model.
            headers={1:'NNR (μg g<sup>−1</sup> day<sup>−1</sup>)',4:'NMR (μg g<sup>−1</sup> day<sup>−1</sup>)',7:'NH<sub>4</sub><sup>+</sup>-N (μg g<sup>−1</sup>)',10:'NO<sub>3</sub><sup>−</sup>N (μg g<sup>−1</sup>)',13:'MB-C (μg g<sup>−1</sup>)',19:'ST (°C)'}
            from bs4 import BeautifulSoup
            for c in g['cells']:
                if c['row']==0 and c['column'] in headers:
                    c['native_html_before_header_review']=c['html'];c['html']=headers[c['column']]
                    c['text']=BeautifulSoup(c['html'],'html.parser').get_text(' ',strip=True)
                    c['source_status']='visually_transcribed_header_due_to_broken_unicode_map'
        save(dest/'source_grid.json',g)
        (dest/'source_grid.html').write_text('<meta charset="utf-8"><style>table{border-collapse:collapse}td{border:1px solid #aaa;padding:5px;white-space:nowrap}sup,sub{font-size:70%}</style>'+html_grid(g),encoding='utf-8')
        # Higher-resolution rerender only this already detected region. No new layout scan.
        with fitz.open(pdf) as d:
            page=d[target['pdf_page']-1]
            pix=page.get_pixmap(dpi=300,clip=fitz.Rect(target['source_bbox_points']),alpha=False)
            im=Image.frombytes('RGB',[pix.width,pix.height],pix.samples).rotate(-target['orientation']['rotation_clockwise'],expand=True)
            im.save(dest/'original_300dpi.png')
        factor=im.width/profile['x'][-1];tiles=[]
        parts=[dict(r0=0,r1=g['rows'],c0=a,c1=b) for a,b in profile.get('groups',[])] or [dict(r0=a,r1=b,c0=0,c1=g['columns']) for a,b in profile['panels']]
        for i,p in enumerate(parts):
            y0,y1=[round(profile['y'][k]*factor) for k in [p['r0'],p['r1']]]
            x0,x1=[round(profile['x'][k]*factor) for k in [p['c0'],p['c1']]]
            if p['c0']:
                # Repeat the actual first column as an image; never replace it with transcribed labels.
                label_width=profile['x'][1]
                if profile.get('sections'):
                    label_width=max(label_width,max(cg['bbox'][2]+6 for c in g['cells'] if c['row'] in profile['sections'] for cg in c['glyphs']))
                label=Image.new('RGB',(round(label_width*factor),y1-y0),'white')
                label.paste(im.crop((0,y0,round(profile['x'][1]*factor),y1)),(0,0))
                for sr in profile.get('sections',[]):
                    sy0,sy1=[round(profile['y'][k]*factor) for k in [sr,sr+1]]
                    label.paste(im.crop((0,sy0,round(label_width*factor),sy1)),(0,sy0-y0))
                right=im.crop((x0,y0,x1,y1));tile=Image.new('RGB',(label.width+16+right.width,right.height),'white');tile.paste(label,(0,0));tile.paste(right,(label.width+16,0))
            else:tile=im.crop((x0,y0,x1,y1))
            name=f'tile_{i+1:02d}.png';tile.save(dest/name)
            cols=([0]+list(range(p['c0'],p['c1']))) if p['c0'] else list(range(p['c1']))
            tiles.append(dict(file=key+'/'+name,sha256=digest(dest/name),expected_rows=p['r1']-p['r0'],expected_columns=len(cols),global_rows=list(range(p['r0'],p['r1'])),global_columns=cols,pixel_size=list(tile.size)))
        rec=dict(key=key,paper=paper,region=region,pdf_page=target['pdf_page'],source_sha256=manifest['source_sha256'],source_crop_sha256=digest(crop),geometry_profile=profile,reference='source_grid.json',tiles=tiles,source_accuracy_verified=False,analysis_ready=False)
        save(dest/'region_manifest.json',rec);records.append(rec)
    save(bundle/'manifest.json',{'version':'1.4.1-region-repair','region_count':6,'regions':records,'scope':'Only these six source-hash-bound regions. No whole-paper or whole-population scan.','user_balance_before':140.3,'rate_cu_per_hour':1.94,'other_sessions_user_reported':False})
    print(json.dumps({'regions':len(records),'tiles':sum(len(x['tiles']) for x in records),'source_cells':sum(len(json.loads((bundle/x['key']/'source_grid.json').read_text(encoding='utf-8'))['cells']) for x in records)},ensure_ascii=False))

if __name__=='__main__':main()
