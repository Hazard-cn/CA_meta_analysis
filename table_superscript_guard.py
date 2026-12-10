"""Source-bound numeric-marker review. Never infer missing numbers or symbol meanings."""
from pathlib import Path
from collections import Counter,defaultdict
from hashlib import sha256
from statistics import median
import json,math,re
import pymupdf
from bs4 import BeautifulSoup
from typography_v1 import candidate,canonical,preview_html,SourceTypography as LegacySource,NUM
VERSION='1.1.0'
MARKERS='*•'
NUMERIC_CELL=re.compile(rf'^(?P<number>{NUM})(?P<suffix>[*•a-zA-Z†‡£¥€μ¶§]*?(?:\([+−-]?\d+(?:\.\d+)?\)[a-zA-Z†‡£¥€μ¶§]*)?)$')
def simple_text(value):
    return canonical(re.sub(r'[${}^_]','',value))
def numeric_cell(value):
    return NUMERIC_CELL.fullmatch(simple_text(value))
class SourceTypography(LegacySource):
    def __init__(self,pdf_path,expected_sha256=None,registry_path=None):
        super().__init__(pdf_path,expected_sha256)
        registry=Path(registry_path or Path(__file__).with_name('verified_glyphs.json'))
        self.registry=json.loads(registry.read_text(encoding='utf-8'))['entries'] if registry.exists() else []
        self.cache={}
    def cells(self,page_number,bbox):
        key=(page_number,tuple(bbox))
        if key in self.cache:return self.cache[key]
        page=self.doc[page_number-1];native=pymupdf.Rect(bbox)*page.derotation_matrix
        aliases={};alias_evidence={}
        for f in page.get_fonts(full=True):
            name=f[3].split('+')[-1]
            relevant=[r for r in self.registry if r['source_sha256']==self.sha256 and r['review_status']=='visually_verified']
            if not relevant:continue
            fingerprint=sha256(self.doc.extract_font(f[0])[3]).hexdigest()
            for r in relevant:
                if r['embedded_font_sha256']==fingerprint:
                    aliases[(name,chr(r['raw_codepoint']))]=r['unicode'];alias_evidence[(name,chr(r['raw_codepoint']))]=r
        lines=[];angles=Counter();visible=self.visible_chars(page_number-1)
        trace=page.get_texttrace()
        def is_drawn(c):
            if any(abs(c['origin'][0]-xy[0])<=.2 and abs(c['origin'][1]-xy[1])<=.2 for xy in visible.get(c['raw_c'],[])):return True
            mapping=c.get('alias_evidence')
            if not mapping or 'texttrace_glyph_id' not in mapping:return False
            # A broken ToUnicode map may yield U+FFFD in trace. Match the reviewed
            # embedded-font glyph ID AND font name AND exact rendered origin.
            return any(s['type'] in (0,1) and s.get('opacity',0)>=.9 and s['font'].split('+')[-1]==c['font'] and any(t[0]==mapping['texttrace_codepoint'] and t[1]==mapping['texttrace_glyph_id'] and abs(t[2][0]-c['origin'][0])<=.2 and abs(t[2][1]-c['origin'][1])<=.2 for t in s['chars']) for s in trace)
        for b in page.get_text('rawdict',clip=native)['blocks']:
            for line in b.get('lines',[]):
                chars=[]
                for s in line['spans']:
                    for c in s['chars']:
                        if c['c'].isspace():continue
                        raw=c['c'];font=s['font'].split('+')[-1];normalized=aliases.get((font,raw),raw)
                        chars.append({**c,'raw_c':raw,'c':normalized,'size':s['size'],'font':font,'alias_evidence':alias_evidence.get((font,raw))})
                if not chars:continue
                angle=round((math.degrees(math.atan2(line['dir'][1],line['dir'][0]))+page.rotation)/90)*90%360
                angles[angle]+=len(chars);lines.append((line,chars))
        dominant=angles.most_common(1)[0][0] if angles else 0
        turn=(-dominant)%360;rad=math.radians(turn)
        def reading_point(origin):
            p=pymupdf.Point(origin)*page.rotation_matrix
            return p.x*math.cos(rad)-p.y*math.sin(rad),p.x*math.sin(rad)+p.y*math.cos(rad)
        items=[]
        for line,chars in lines:
            text=''.join(c['c'] for c in chars);m=numeric_cell(text)
            if not m:continue
            nums=chars[:len(m['number'])]
            if not nums:continue
            origins=[reading_point(c['origin']) for c in nums];x=min(p[0] for p in origins);y=median(p[1] for p in origins)
            drawn=all(is_drawn(c) for c in chars)
            items.append({'number':m['number'],'suffix':m['suffix'],'text':text,'chars':chars,'dir':line['dir'],'native_bbox':list(line['bbox']),'display_bbox':list(pymupdf.Rect(line['bbox'])*page.rotation_matrix),'x':x,'y':y,'visible':drawn,'font_size':median(c['size'] for c in nums)})
        rows=[]
        for item in sorted(items,key=lambda x:(x['y'],x['x'])):
            if rows and abs(item['y']-rows[-1]['y'])<max(.4,item['font_size']*.2):rows[-1]['items'].append(item)
            else:rows.append({'y':item['y'],'items':[item]})
        for row in rows:row['items'].sort(key=lambda x:x['x']);row['numbers']=[x['number'] for x in row['items']]
        self.cache[key]=rows
        return rows
def bindings(table,source_rows):
    html_rows=table.find_all('tr');numeric=[]
    for row in html_rows:
        numeric.append([(i,m) for i,c in enumerate(row.find_all(['td','th'],recursive=False)) if (m:=numeric_cell(c.get_text(' ',strip=True)))])
    matches={i:[j for j,s in enumerate(source_rows) if [m['number'] for _,m in row]==s['numbers']] for i,row in enumerate(numeric) if row}
    # Resolve repeated numeric rows only between independently unique neighbouring rows.
    for _ in range(4):
        for i,options in matches.items():
            if len(options)<=1:continue
            before=[v[0] for k,v in matches.items() if k<i and len(v)==1]
            after=[v[0] for k,v in matches.items() if k>i and len(v)==1]
            lo=max(before) if before else -1;hi=min(after) if after else len(source_rows)
            matches[i]=[j for j in options if lo<j<hi]
    mapped={}
    for ri,options in matches.items():
        if len(options)!=1:continue
        j=options[0]
        # A source row cannot authorize two different OCR rows.
        if sum(v==[j] for v in matches.values())!=1:continue
        for ordinal,(ci,m) in enumerate(numeric[ri]):mapped[(ri,ci)]=(source_rows[j]['items'][ordinal],{'method':'exact_numeric_row_and_neighbour_order','source_row_numbers':source_rows[j]['numbers'],'source_row_y':source_rows[j]['y']})
    return mapped
def typography(item):
    suffix=item['suffix']
    if not item['visible']:return {'decision':'review_required','reason':'source_text_not_visibly_drawn'}
    if not suffix or any(c not in MARKERS for c in suffix):return {'decision':'review_required','reason':'source_marker_not_supported'}
    chars=item['chars'];nums=chars[:len(item['number'])];markers=chars[len(item['number']):]
    normal=(-item['dir'][1],item['dir'][0]);base=lambda cs:median(c['origin'][0]*normal[0]+c['origin'][1]*normal[1] for c in cs)
    font=median(c['size'] for c in nums);ratio=median(c['size'] for c in markers)/font;shift=base(markers)-base(nums)
    result={'source_text':item['text'],'source_bbox':item['native_bbox'],'display_bbox':item['display_bbox'],'number_font_size_pt':font,'marker_font_ratio':ratio,'marker_baseline_shift_pt':shift,'visible_source_text_verified':True,'source_marker':suffix,'glyph_mapping':[c['alias_evidence'] for c in markers if c['alias_evidence']]}
    if .98<=ratio<=1.02 and abs(shift)<=max(.15,font*.025):return {**result,'decision':'inline','reason':'same_visible_font_size_and_baseline'}
    if ratio<=.88 and shift<=-.12*font:return {**result,'decision':'keep_superscript','reason':'source_superscript_confirmed'}
    return {**result,'decision':'review_required','reason':'typography_not_decisive'}
def guard_table_html(raw_html,source,page_number,bbox_points):
    soup=BeautifulSoup(raw_html,'html.parser');changes=[];rows=source.cells(page_number,bbox_points)
    all_source=[x for r in rows for x in r['items']]
    for ti,table in enumerate(soup.find_all('table')):
        mapped=bindings(table,rows);candidates=[]
        for ri,row in enumerate(table.find_all('tr')):
            for ci,cell in enumerate(row.find_all(['td','th'],recursive=False)):
                if parsed:=candidate(cell):candidates.append((ri,ci,cell,parsed))
        counts=Counter(x[3]['number'] for x in candidates)
        for ri,ci,cell,parsed in candidates:
            entry={'table_index':ti,'html_row_index':ri,'html_cell_index':ci,'before':cell.decode_contents(),**parsed}
            bound=mapped.get((ri,ci));item=None;binding={}
            if bound:item,binding=bound
            else:
                source_matches=[x for x in all_source if x['number']==parsed['number']]
                if counts[parsed['number']]==1 and len(source_matches)==1:item=source_matches[0];binding={'method':'unique_exact_numeric_cell_in_region'}
            evidence=typography(item)|{'binding':binding} if item else {'decision':'review_required','reason':'source_row_or_column_not_uniquely_bound'}
            action='review_required';source_marker=evidence.get('source_marker')
            if evidence['decision']!='review_required' and source_marker!=parsed['stars']:
                # Only a reviewed, fingerprint-bound source mapping may change a symbol.
                if source_marker=='•' and parsed['stars']=='*' and evidence.get('glyph_mapping'):
                    cell.clear();cell.append(parsed['number']);tag=soup.new_tag('sup');tag.string='•';cell.append(tag);action='marker_symbol_corrected'
                else:evidence.update(decision='review_required',reason='marker_count_or_identity_conflict')
            elif evidence['decision']=='inline':cell.clear();cell.append(parsed['number']+' '+parsed['stars']);action='corrected'
            elif evidence['decision']=='keep_superscript':action='preserved'
            changes.append({**entry,'after':cell.decode_contents(),'action':action,'evidence':evidence})
    n=sum(x['action']=='corrected' for x in changes);symbols=sum(x['action']=='marker_symbol_corrected' for x in changes)
    result=str(soup) if n or symbols else raw_html
    audit={'guard_version':VERSION,'source_pdf':source.path,'source_sha256':source.sha256,'pdf_page':page_number,'source_table_bbox_points':list(bbox_points),'raw_html_sha256':sha256(raw_html.encode()).hexdigest(),'output_html_sha256':sha256(result.encode()).hexdigest(),'candidate_cells':len(changes),'corrected_cells':n,'marker_symbol_corrected_cells':symbols,'preserved_superscript_cells':sum(x['action']=='preserved' for x in changes),'review_required_cells':sum(x['action']=='review_required' for x in changes),'changes':changes,'scope':'Exact numeric row/column binding; preserve numbers, unit exponents and letter markers. Symbol substitution requires reviewed PDF+embedded-font fingerprints. No general accuracy certification.'}
    return result,audit
