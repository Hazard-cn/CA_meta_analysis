"""Independent pair-level audit. No dependency on a paper's formal v3.1 grade or sidecar count."""
from collections import Counter,defaultdict
from functools import lru_cache
from itertools import product
import math
import re
import unicodedata

import fitz
from meta50_adapter import H,OUT,BOOK,read,rows,write,save,number
import v3_scope

CONFIG=v3_scope.load_config()
RULES=v3_scope.load_rules()
UNKNOWN={'','unclear','unspecified','unknown','not reported','mixed/unclear'}
def norm(s):
    return ' '.join(unicodedata.normalize('NFKC',str(s or '')).lower().replace('−','-').replace('–','-').replace('—','-').split())
def known(s):
    return norm(s) not in UNKNOWN
def years(s):
    return tuple(sorted(set(re.findall(r'\b(?:19|20)\d{2}\b',norm(s)))))
def on_page(page,x):
    if number(x) is None:return False
    s=format(number(x),'.12g')
    return bool(re.search(r'(?<![\d.])'+re.escape(s)+(r'0*' if '.' in s else r'(?:\.0+)?')+r'(?![\d]|\.\d)',page.replace(',','')))
def fig_num(s):
    m=re.search(r'\b(?:fig(?:ure)?s?\.?|table|tbl\.?|tab\.?|t)\s*([0-9]+[a-z]?)',norm(s))
    return m[1].rstrip('abcdefghijklmnopqrstuvwxyz') if m else ''
def field_scope(row):
    k=row['outcome_id'];fam,tier=v3_scope.outcome_to_family(k,CONFIG) if k else ('','')
    if fam:return (k,fam) if tier in ('main','secondary') else ('','')
    mapped=v3_scope.classify(row,CONFIG,RULES)
    return (mapped['outcome_id'],mapped['family']) if mapped['scope']=='in_scope' and mapped['outcome_id'] else ('','')
def struct(c,t,a,pid):
    if t.get('core_design_identity',t['tillage_category']) not in ('NT','RT','CA_system') or a['tillage_category']!='CT':return '','缺 CT 对 CA 的设计绑定'
    if pid=='A9746' and t['arm_id'][-1:]!=a['arm_id'][-1:]:return '','升温因子不匹配'
    if not c or not c.get('experiment_id') or c['experiment_id']!=t['experiment_id'] or t['experiment_id']!=a['experiment_id']:return '','缺试验或对比设计绑定'
    if c['comparator_eligible']=='no':return '','原对照声明不适格'
    changed=norm(c['components_changed']);label=' '.join([changed,norm(c['contrast_type'])])
    if t.get('core_design_identity')=='CA_system' and re.search(r'(?:till|system|package|basin|bed|agriculture|ca |furrow)',label) and (c['cointerventions_balanced']=='yes' or re.search(r'combined|package|system|whole.system',label)):
        return '联合干预','原试验明确命名的 CA 系统，处理范围按原设计保留'
    fields=('n_fertilizer_kg_ha_yr','p_fertilizer_kg_ha_yr','k_fertilizer_kg_ha_yr','organic_amendment_mg_ha_yr','irrigation_amount_mm_yr','residue_management','cover_crop_present','crop_diversity_category')
    diffs=[k for k in fields if known(t[k]) and known(a[k]) and norm(t[k])!=norm(a[k]) and not (number(t[k]) is not None and number(t[k])==number(a[k]))]
    if pid=='A9746':
        levels={'A9746_A_CTW':'warm','A9746_A_NTW':'warm','A9746_A_CTN':'ambient','A9746_A_NTN':'ambient'}
        if levels.get(t['arm_id']) is None or levels[t['arm_id']]!=levels.get(a['arm_id']):return '','升温因子不匹配'
        return '联合干预','同一升温层，耕作、秸秆处置及基施氮构成已记录的组合'
    if pid=='A9704':
        def side(s):return re.sub('(^|_)N?CT(_|$)|(^|_)NT(_|$)','_',s)
        if side(t['arm_id'])==side(a['arm_id']):return '联合干预','同氮肥与覆盖因子或相同边际范围，比较翻埋与地表覆盖系统'
    if pid=='A9714' and a['arm_id'].endswith('-CT') and t['arm_id'].startswith('A9714-ARM-NT'):return '联合干预','CT 无覆盖作物，对比对应 NT 与覆盖作物组合'
    # A contrast is the design binding. Missing management cells cannot establish equivalence.
    if not known(changed) and c['contrast_type'] not in ('tillage_only','whole_system','multi_component'):return '','缺已声明的干预组成'
    clean=re.sub(r'(same|no difference in|identical|equal|unchanged)\s+(?:residues?|fertili[sz]\w*|irrigation|rotation|cover crops?)','',label)
    joint=bool(re.search(r'residue|straw|cover.crop|diversity|rotation|mulch placement|fertili[sz]|nitrogen|irrigation|whole.system|multi.component|cropping.system|crop establishment',clean))
    if c['cointerventions_balanced']=='yes' and not diffs:
        if not joint and not re.search(r'till|plough|plow|inversion|disturbance|耕',clean):return '','比较因子含义待核'
        return ('联合干预' if joint else '纯耕作'),'已声明对比和共同干预，已填结构化因子相容'
    if pid=='A9747' and tid_is_strip(t) and a['arm_id']=='A9747_P':return '联合干预','同季冬小麦，条带旋耕与播种方式共同变化；深松在分季键内区分'
    declared_system=bool(re.search(r'combined|package|whole.system|confound|multi.component',norm(c['comparison_notes'])+' '+label))
    if joint and changed and (c['contrast_type'] in ('multi_component','whole_system') or c['cointerventions_balanced']=='yes' or declared_system):
        return '联合干预','已声明的系统差异 '+', '.join(diffs)
    return '','共同干预或系统差异归属待核'

def tid_is_strip(arm):
    return arm['arm_id'] in ('A9747_SR','A9747_SRS')

def raw_number(r):
    text=norm(r['value_raw']).replace(',','')
    m=re.match(r'^([+-]?(?:\d+(?:\.\d*)?|\.\d+))',text)
    return number(m[1]) if m else None
def unitkey(s):
    return ' '.join(str(s).replace('−','-').replace('–','-').split())

def area_mass(s):
    match=re.fullmatch(r'(mg|g|kg|Mg|t)(/ha|/m2|/m²| ha-1| m-2)',unitkey(s))
    if not match:return None
    mass={'mg':1e-6,'g':.001,'kg':1,'Mg':1000,'t':1000}[match[1]]
    return mass/(10000 if 'ha' in match[2] else 1)

def scalar_unit(r):
    rep=r['unit_reported'];std=r['unit_standard'];f=number(r['unit_conversion_factor'])
    raw=raw_number(r);mean=number(r['mean_value'])
    if not known(rep):return '',None
    if f is not None and f<=0:return '',None
    if std and unitkey(std)!=unitkey(rep):
        if f is None or raw is None or mean is None or not math.isclose(raw*f,mean,rel_tol=.00051,abs_tol=1e-8):return '',None
        a,b=area_mass(rep),area_mass(std)
        if a is None or b is None or not math.isclose(a/b,f,rel_tol=1e-9):return '',None
        return unitkey(std),f
    if f not in (None,1):return '',None
    return unitkey(std or rep),1

class Audit:
    def __init__(self,p,d):
        self.p=p;self.pid=p['paper_id'];w=H/'papers'/self.pid
        self.w=w;self.d=d
        from pathlib import Path
        with fitz.open(stream=Path(p['source_pdf']).read_bytes(),filetype='pdf') as doc:
            self.pages=['']+[norm(page.get_text('text')) for page in doc]
        self.grid={r['id']:r for r in read(w/'frozen_fields.json')}
        self.assets={r['key']:r for r in read(w/'frozen_inventory.json')['assets']}
        self.fig=read(w/'final_figures.json')
        self.check=read(w/'source_check.json')
        self.exp={r['experiment_id']:r for r in rows(d/'experiments.csv')}
        self.rep_source={}
        words={'two':2,'three':3,'four':4,'five':5,'six':6,'eight':8}
        count=r'(two|three|four|five|six|eight|[2-9])'
        if len(self.exp)==1:
            for pi,page in enumerate(self.pages[1:],1):
                if re.search(r'\b(?:each treatment|per treatment|treatment combination|randomi[sz]ed (?:complete )?block)\b',page):
                    for pattern in (r'(?:each treatment|each tillage treatment).{0,40}?'+count+r' (?:replicate plots|replicates|replications)\b',count+r' (?:replicate plots|field replicates|replications) (?:per|for each) treatment\b'):
                        for match in re.finditer(pattern,page):
                            key=match[1];n=words.get(key,int(key) if key.isdigit() else 0)
                            self.rep_source.setdefault(n,(pi,match[0]))
        self.arm={r['arm_id']:r for r in rows(d/'treatment_arms.csv')}
        for raw in rows(w/'five_tables/treatment_arms.csv'):
            arm=self.arm.get(raw['arm_id'])
            if arm is None:continue
            arm['core_design_identity']=arm['tillage_category']
            label=norm(raw['tillage_name_reported']+' '+raw['arm_label_reported'])
            if arm['tillage_category'] in ('unclear','other','') and norm(raw['tillage_category']).replace('_',' ').startswith('conservation agriculture') and re.search(r'\bca\b|basins?|raised beds?|derdero',label) and any('conservation agriculture' in page for page in self.pages):
                arm['core_design_identity']='CA_system'
        self.ev={r['arm_observation_id']:r for r in rows(d/'observation_evidence.csv')}
        self.original={(r['record'],r['field']):r['first_extraction'] for r in read(d/'retained_field_details.json')}
    def obs(self,r):
        oid=r['arm_observation_id']; frozen_id=oid.removeprefix(self.pid+'_FIG_')
        g=self.grid.get(frozen_id,{}); f=self.fig.get(frozen_id,{});asset=self.assets.get(g.get('asset'),{})
        kind=r['data_location_type'];page=int(r['source_pdf_page']) if r['source_pdf_page'].isdigit() else 0
        txt=self.pages[page] if 0<page<len(self.pages) else ''
        source=r['source_row_or_text']; loc=r['table_figure_id']
        outcome,family=field_scope(r)
        unit,factor=scalar_unit(r)
        year=r['measurement_year'] or self.original.get((oid,'measurement_year'),'') or r['season_label']
        if not years(year):year=' '.join(years(' '.join([r['measurement_start_date'],r['measurement_end_date'],r['season_label'],g.get('outcome',''),g.get('panel',''),g.get('position','')]))) or year
        crop=norm(r['crop_name']);depth=(r['soil_depth_top_cm'],r['soil_depth_bottom_cm'])
        if not crop and g:
            hits=set(re.findall(r'\b(?:maize|corn|wheat|soybean|canola|rice|barley|cotton|sorghum|potato|sugar beet)\b',norm(' '.join(str(g.get(k,'')) for k in ('outcome','panel','position')))))
            if len(hits)==1:crop=hits.pop()
        reasons=[];mean=number(r['mean_value']);raw=raw_number(r)
        if not r['experiment_id'] or r['experiment_id'] not in self.exp or self.arm.get(r['arm_id'],{}).get('experiment_id')!=r['experiment_id']:reasons.append('观测与处理的试验外键未对齐')
        if family and not v3_scope.metric_allowed(family,r['outcome_metric'],CONFIG):reasons.append('结局计量口径待核')
        desc=norm(r['outcome_name_reported']+' '+g.get('outcome',''))
        if ((family=='SWC' and re.search(r'wilting point|field capacity|plant.available|change in soil water storage|^deltas',desc))
                or (family in ('SOC','MBC') and re.search(r'aggregate.associated|aggregate fractions|in sand.free aggregates|in aggregate size|in aggregate fraction|change in soil organic carbon stock',desc))
                or (family=='SOC' and ('organic matter' in desc or re.search(r'\bsom\b',desc)))):
            reasons.append('派生量、组分或替代指标，须单列')
        if re.search(r'unclear|unit conflict|inconsistent|not the same',norm(r['unit_reported'])):reasons.append('单位或换算缺依据')
        if not unit:reasons.append('单位或换算缺依据')
        if not known(crop):reasons.append('作物或轮作范围缺绑定')
        if not years(year):reasons.append('年份或跨年时期缺绑定')
        if re.search(r'conflict|also stated|inconsistent',norm(year)):reasons.append('来源时期冲突')
        soil=(outcome in ('SC01','SC02','SB01','WT01','WT02'))
        if not crop and soil:
            rotation=self.arm.get(r['arm_id'],{}).get('crop_sequence','')
            if known(rotation):
                crop='轮作系统 '+norm(rotation)
                reasons=[v for v in reasons if v!='作物或轮作范围缺绑定']
        if soil and (number(depth[0]) is None or number(depth[1]) is None or number(depth[0])>=number(depth[1])):reasons.append('土层缺上下界')
        if mean is None:reasons.append('缺均值')
        if not txt:reasons.append('缺原文物理页')
        if r['outlier_flag']=='confirmed' or (mean is not None and v3_scope.plausible(outcome,unit,str(mean),CONFIG) is False):reasons.append('数值超范围待核')
        if kind=='figure':
            box=f.get('box') or []
            locnum=fig_num(loc);fgscope=' '.join([g.get('error',''),asset.get('caption','')])
            if not g or str(g.get('page'))!=str(page) or not locnum or f.get('arm')!=r['arm_id'] or not f.get('locator') or len(box)!=4 or not all(isinstance(i,(float,int)) and 0<=i<=1 for i in box) or not (box[0]<box[2] and box[1]<box[3]):
                reasons.append('图点或面板绑定待核')
            elif not re.search(r'\bfig(?:ure)?\.?\s*'+locnum+r'\b',txt):reasons.append('原页图号待核')
            if f.get('mean_flag') or f.get('mean_status')!='read' or number(f.get('mean'))!=mean:reasons.append('图均值未可靠读出')
        elif kind in ('text','table'):
            fgscope=''
            if not source and not (r['row_context'] and r['column_context']):reasons.append('缺行列或正文定位')
            if kind=='table':
                ref=re.search(r'\b(?:table|tbl\.?|tab\.?|t)\s*(\d+)\b',norm(loc))
                if not ref or not re.search(r'\b(?:table|tab\.?)\s*'+ref[1]+r'\b',txt):reasons.append('原页表号待核')
                elif mean is not None:
                    native_blocks=re.split(r'(?=\b(?:table|fig\.)\s*\d+\b)',txt)
                    table_blocks=[b for b in native_blocks if re.match(r'(?:table|tab\.?)\s*'+ref[1]+r'\b',b)]
                    if not any(on_page(b,raw if raw is not None else mean) for b in table_blocks):reasons.append('均值未定位到指定表内')
            elif not source:reasons.append('缺正文引文')
            if mean is not None and not on_page(txt,raw if raw is not None else mean):reasons.append('原页数值待核')
            if raw is not None and factor and mean is not None and not math.isclose(raw*factor,mean,rel_tol=.00051,abs_tol=1e-8):reasons.append('原值与入表均值不符')
        else:fgscope='';reasons.append('来源类型待核')
        if re.search(r'\b(?:baseline only|pre.treatment baseline|pretreatment baseline|not an arm mean|site baseline|range only|control.relative|percent difference|relative change from baseline)\b',norm(' '.join((r['outcome_name_reported'],r['data_quality_code'],r['extraction_notes'][:180])))) or (self.pid=='A9704' and '1993'==str(year) and fig_num(loc) in ('6','7')):reasons.append('非处理终点均值')
        if self.pid=='A9702' and outcome=='FP01' and str(year)=='2016' and mean is None:reasons.append('原文仅报告无显著差异')
        weights=[];ty=r['uncertainty_type'];err=number(r['uncertainty_value'])
        if ty not in ('SD','SE','SEM'):weights.append('误差类型非 SD/SE 或未定')
        if err is None or err<=0:weights.append('无可用正误差')
        bad=re.search(r'untyped|not (?:defined|specified)|unclear|contradict|not identify|temperature.*(?:not|instead)|pooled standard error|least significant difference',norm(g.get('error','')))
        if kind=='figure':
            fgcaption=norm(asset.get('caption',''))
            pat=r'\b(?:sd|standard deviations?)\b' if ty=='SD' else r'\b(?:sem?|standard errors?)\b'
            if bad or f.get('error_flag') or f.get('error_status')!='read' or f.get('error_type')!=ty or number(f.get('error_value'))!=err or not re.search(pat,fgcaption) or not re.search(pat,txt):weights.append('图注或误差端点待核')
        elif err is not None and ty in ('SD','SE','SEM'):
            pat=r'\b(?:sd|standard deviations?)\b' if ty=='SD' else r'\b(?:sem?|standard errors?)\b'
            # Isolate the table caption/notes or the original sentence. A label on another page object is insufficient.
            locref=fig_num(loc) or (ref[1] if kind=='table' and ref else '')
            chunks=re.split(r'(?=\b(?:table|fig\.)\s*\d+\b)',txt)
            passage=' '.join(x for x in chunks if kind=='table' and re.match(r'table\s*'+re.escape(locref)+r'\b',x) and on_page(x,raw if raw is not None else mean))
            if kind=='text':passage=norm(source) if norm(source).strip(" '\"") in txt else ''
            if not re.search(pat,passage) or not on_page(passage,err):weights.append('原文误差定义或数值待核')
        error_factor=1
        if factor not in (None,1) and err is not None:
            ev=self.ev.get(oid,{})
            if ev.get('uncertainty_scale')=='reported' and unitkey(ev.get('uncertainty_unit',''))==unitkey(r['unit_reported']):
                error_factor=factor
            else:weights.append('误差换算尺度待核')
        n=number(r['n']); ex=self.exp.get(r['experiment_id'],{})
        check=self.check; rep=number(ex.get('replicate_units'));sample=norm(r['arm_id']+' '+self.arm.get(r['arm_id'],{}).get('arm_label_reported',''))
        nverified=(check.get('field')=='试验设计报告的独立重复数' and check.get('assessed') and number(check.get('expected'))==rep and rep and rep>=2 and ex.get('experimental_unit','').lower().find('tube')<0 and 0<int(check.get('page') or 0)<len(self.pages) and len(self.exp)==1)
        nproof=(str(check.get('page'))+' | '+str(check.get('original_quote',''))) if nverified else ''
        if not nverified and rep in self.rep_source and len(self.rep_source)==1 and 'plot' in norm(ex.get('experimental_unit','')+' '+ex.get('treatment_summary','')):
            nverified=True
            nproof=' | '.join(map(str,self.rep_source[rep]))
        if n is None and nverified:n=rep
        if not nverified or n!=rep or not n or not n.is_integer() or re.search(r'marg|pool|averaged across',sample) or re.search(r'subsampl|technical replicate',norm(r['extraction_notes'])):weights.append('独立重复数或均值聚合层级待核')
        originalmetric=self.original.get((oid,'outcome_metric'),'')
        # Preserve differences (e.g. stock changes, mass basis) even when legacy enums converge.
        panel=g.get('panel','')
        # A9746 explicitly separates CT and NT into panels measuring the same response at the same dates.
        panelkey='' if self.pid=='A9746' and g.get('asset')=='GRAPH_A9746_fig05' else norm(panel)
        stage=norm(r['crop_stage'])
        if self.pid=='A9746' and '16-17 october 2013' in norm(r['timepoint_within_year']):stage=stage.removesuffix(' (not plowed in nt)')
        method=norm(r['measurement_method'])
        if self.pid=='A9702' and outcome=='FP01' and method.startswith('destructive harvest') and '14%' in method and 'grain moisture was adjusted to 14%' in self.pages[3]:
            method='study grain harvest protocol; 14% moisture (PDF p3)'
        key=(r['experiment_id'],outcome,norm(r['outcome_name_reported']),norm(r['outcome_metric']),norm(originalmetric),crop,tuple(years(year)),norm(r['season_label']),stage,norm(r['timepoint_within_year']),r['measurement_start_date'],r['measurement_end_date'],*depth,r['depth_basis'],method,unit,kind,str(page),norm(loc),panelkey,norm(g.get('position','')))
        return dict(row=r,g=g,f=f,asset=asset,key=key,oid=oid,scope=family,unit=unit,crop=crop,year=year,depth='–'.join(depth),page=page,loc=loc or source,mean=mean,err=err,ty=ty,n=n,nproof=nproof,reasons=reasons,weights=weights,sd=error_factor*(err*math.sqrt(n) if ty in ('SE','SEM') else err) if not weights else None)

