"""P3 checks and field-level repair locks. Agreement is never source verification."""
import copy
import math
import re
from collections import Counter
from .legacy.provenance import canonical, quote_match
from .util import packed

def number(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)

def token_sequence(needle,haystack):
    tokens=lambda s:re.findall(r'[\w.]+',canonical(str(s)))
    a,b=tokens(needle),tokens(haystack)
    return bool(a) and any(b[i:i+len(a)]==a for i in range(len(b)-len(a)+1))

def token_present(value,text):
    if not number(value): return False
    for token in re.findall(r'(?<![\w.])[+−-]?\d+(?:[,.]\d+)*(?:[eE][+-]?\d+)?',text):
        try:
            if math.isclose(float(token.replace('−','-').replace(',','')),value,rel_tol=1e-8,abs_tol=1e-10): return True
        except ValueError: pass
    return False

def grid_coverage(grid,cells):
    expected = {g['cell_id'] for g in grid}
    count = Counter(c['cell_id'] for c in cells)
    missing, extra = sorted(expected-count.keys()), sorted(count.keys()-expected)
    duplicates = sorted(k for k,v in count.items() if v!=1)
    return {'expected':len(expected),'extracted':sum(count[k]==1 for k in expected),
            'missing':missing,'extra':extra,'duplicates':duplicates,
            'complete':not(missing or extra or duplicates)}

def units(domain,metric,unit):
    original = unit.strip()
    u = original.replace('−','-').replace('⁻','-').replace('¹','1').replace('³','3').replace('²','2').replace('^','').replace(' ','').replace('·','')
    u = u.replace('CO2-C','C').replace('CO₂-C','C')
    if metric=='bulk_density':
        if u in ('g/cm3','gcm-3','Mg/m3','Mgm-3'): return 'Mg/m3',1
        if u in ('kg/m3','kgm-3'): return 'Mg/m3',.001
    if domain=='Yield':
        if u in ('Mg/ha','Mgha-1','t/ha','tha-1','tonne/ha'): return 'kg/ha',1000
        if u in ('kg/ha','kgha-1'): return 'kg/ha',1
        if u in ('g/m2','gm-2'): return 'kg/ha',10
        if u in ('kg/m2','kgm-2'): return 'kg/ha',10000
    if domain=='SWC' and metric in ('volumetric','gravimetric'):
        if u=='%': return ('m3/m3' if metric=='volumetric' else 'g/g'),.01
        if u in ('g/kg','gkg-1') and metric=='gravimetric': return 'g/g',.001
        if u in ('m3/m3','m3m-3','cm3/cm3','cm3cm-3') and metric=='volumetric': return 'm3/m3',1
        if u in ('g/g','gg-1') and metric=='gravimetric': return 'g/g',1
    if domain in ('SOC','MBC'):
        u=re.sub(r'(?:whole|dry)?soil$', '',u)
        u=u.replace('C','')
        if u=='%': return ('g C/kg',10) if domain=='SOC' else ('mg C/kg',10000)
        if u in ('g/kg','gkg-1'): return ('g C/kg',1) if domain=='SOC' else ('mg C/kg',1000)
        if u in ('mg/kg','mgkg-1'): return ('g C/kg',.001) if domain=='SOC' else ('mg C/kg',1)
        if u in ('µg/g','μg/g','ug/g','µgg-1','μgg-1','ugg-1'):return ('g C/kg',.001) if domain=='SOC' else ('mg C/kg',1)
        if u in ('g/g','gg-1'): return ('g C/kg',1000) if domain=='SOC' else ('mg C/kg',1000000)
        if domain=='SOC' and u in ('Mg/ha','Mgha-1','t/ha','tha-1'): return 'Mg C/ha',1
        if domain=='SOC' and u in ('kg/ha','kgha-1'): return 'Mg C/ha',.001
        if domain=='SOC' and u in ('g/m2','gm-2'): return 'Mg C/ha',.01
        if domain=='MBC' and u in ('kg/ha','kgha-1'): return 'kg C/ha',1
        if domain=='MBC' and u in ('g/m2','gm-2'): return 'kg C/ha',10
        if domain=='MBC' and u in ('Mg/ha','Mgha-1','t/ha','tha-1'): return 'kg C/ha',1000
    if domain=='SWC' and metric=='profile_storage_mm':
        if u=='mm': return 'mm',1
        if u=='cm': return 'mm',10
    if domain=='WUE':
        w=u.replace('grain','')
        if w in ('kgha-1mm-1','kg/ha/mm'):return 'kg grain/ha/mm',1
        if w in ('kgm-3','kg/m3'):return 'kg grain/ha/mm',10
    if domain=='CE/SCE/CO2':
        if u in ('mgCm-2h-1','mgC/m2/h'):return 'mg C/m2/h',1
        if u in ('mgCO2m-2h-1','mgCO2/m2/h'):return 'mg C/m2/h',12/44
        if u in ('kgCha-1','kgC/ha'):return 'kg C/ha',1
        if u in ('gCm-2','gC/m2'):return 'kg C/ha',10
        if u in ('kgCO2ha-1','kgCO2/ha'):return 'kg C/ha',12/44
    # No silent factor=1 for an unknown unit. These are exact already-standard units.
    known = {'NUE':{'kg/kg','kgkg-1','%'},'WUE':{'kgha-1mm-1','kg/ha/mm','kgm-3','kg/m3'},
             'Runoff':{'mm','%'},'CE/SCE/CO2':{'mgCm-2h-1','kgCha-1','mgC/m2/h','kgC/ha'}}
    if u in known.get(domain,set()): return original,1
    if domain=='Cost' and re.search(r'(ha-1|/ha)$',u) and re.search(r'(USD|EUR|INR|CNY|\$|€)',u): return original,1
    return None,None

def dispersion(value,validated_n):
    unc,typ=value.get('uncertainty_value'),value.get('uncertainty_type')
    if typ in ('LSD','HSD','SED') or (unc is None and value.get('significance_letter')): return None,'W01'
    if unc is None: return None,'W04'
    if not number(unc) or unc<0 or value.get('error_status','read')!='read': return None,'W02'
    if value.get('uncertainty_scope')=='model_marginal_mean_SEM': return None,'W02'
    if typ=='SD': return unc,None
    if typ in ('SE','SEM'):
        if value.get('uncertainty_n_scope')!='independent_units_per_arm': return None,'W02'
        if not isinstance(validated_n,int) or isinstance(validated_n,bool) or validated_n<1: return None,'R06'
        return unc*math.sqrt(validated_n),None
    return None,'W02'

def standardized(grid,value,validated_n=None):
    unit,factor = units(grid['outcome_domain'],grid['outcome_metric'],value['unit_reported'])
    mean = value['mean_value']*factor if factor is not None and number(value['mean_value']) else None
    sd_raw,_ = dispersion(value,validated_n)
    sd = sd_raw*factor if sd_raw is not None and factor is not None else None
    return {'unit_standard':unit,'unit_conversion_factor':factor,'mean_standard':mean,
            'sd_standard':sd,'variance_standard':sd**2 if sd is not None else None,
            'variance_raw':sd_raw**2 if sd_raw is not None else None}

def check_cell(grid,cell,source,native,region_native):
    assert grid['cell_id']==cell['cell_id'], 'Frozen grid/value cell ID mismatch'
    errors=[]
    def add(code,fields,detail): errors.append({'cell_id':grid['cell_id'],'code':code,'fields':fields,'detail':detail})
    pages=[r['physical_page'] for r in source.get('page_regions',[{'physical_page':source['physical_page']}])]
    if cell['physical_page'] not in pages: add('H12',['physical_page','location','quote'],'Source page mismatch')
    if not cell['location']: add('R02',['location'],'Missing exact cell location')
    if cell['status']=='read' and not number(cell['mean_value']): add('H02',['mean_value','status'],'Read cell has no finite value')
    if cell['status']!='read' and cell['mean_value'] is not None: add('H12',['mean_value','status'],'Unreadable/missing cell contains value')
    if cell['status']!='read' and not cell['missing_reason']: add('H12',['missing_reason'],'Missing reason required')
    if source['kind']=='figure':
        lo,hi=cell['reading_interval_low'],cell['reading_interval_high']
        if cell['status']=='read' and not cell['visual_locator']:
            add('H01',['visual_locator'],'Missing figure locator')
        if cell['status']=='read' and (not all(number(v) for v in (lo,hi,cell['mean_value'])) or not lo<=cell['mean_value']<=hi):
            add('R12',['reading_interval_low','reading_interval_high'],'Single-pass or unresolved figure reading interval')
    elif cell['status']=='read':
        if native.strip():
            for field in ('mean_value','uncertainty_value'):
                if number(cell[field]) and not token_present(cell[field],native): add('H01',[field,'quote'],'Number absent from native page text')
            if not cell['quote'] or not token_sequence(cell['quote'],native): add('R02',['quote'],'Quote tokens absent from native page text')
            if cell['quote'] and not token_present(cell['mean_value'],cell['quote']): add('H01',['mean_value','quote'],'Mean token absent from its own quote')
            if number(cell['uncertainty_value']) and not token_present(cell['uncertainty_value'],cell['quote']):
                add('H01',['uncertainty_value','quote'],'Uncertainty token absent from cell quote')
            local=canonical(region_native or native)
            if source['kind']=='table' and not all(grid.get(k) and token_sequence(grid[k],local) for k in ('row_context','column_context')):
                add('R02',['quote','location'],'Frozen row/column labels not found in source region')
            if region_native and not token_present(cell['mean_value'],region_native): add('H01',['mean_value','quote'],'Mean absent from frozen PDF region')
    if not native.strip():
        add('R02',['quote','location'],'image_only_evidence: no usable native text layer; token/quote verification unassessed')
        if source['kind']=='figure' and cell['status']=='read' and not cell['visual_locator']:
            add('H01',['visual_locator'],'Image-only value requires an exact visual locator')
    elif source['kind']=='figure' and cell['quote'] and not quote_match(cell['quote'],native)[0]:
        add('R02',['quote'],'Figure quote absent from native text layer')
    standard = standardized(grid,cell)
    if standard['unit_conversion_factor'] is None: add('R04',['unit_reported'],'Unsupported or ambiguous unit; no assumed conversion')
    value=standard['mean_standard']
    if number(value):
        bounds={'Yield':(0,100000),'SOC':(0,1000),'MBC':(0,1000000)}
        if grid['outcome_domain']=='SWC' and standard['unit_standard'] in ('m3/m3','g/g'): bounds['SWC']=(0,1)
        if grid['outcome_domain'] in bounds:
            lo,hi=bounds[grid['outcome_domain']]
            if not lo<=value<=hi: add('H04',['mean_value','unit_reported'],'Magnitude outside broad physical plausibility range')
    if standard['variance_standard'] is not None and not math.isclose(standard['variance_standard'],standard['variance_raw']*standard['unit_conversion_factor']**2,rel_tol=1e-12):
        add('H12',['uncertainty_value','unit_reported'],'Variance scaling invariant')
    return errors,standard

def diff_cells(first,blind,figure=False):
    a={r['cell_id']:r for r in first}; b={r['cell_id']:r for r in blind}; findings=[]
    fields=('mean_value','uncertainty_value','uncertainty_type','unit_reported','independent_n','n_unit','uncertainty_n_scope','status','physical_page')
    for key in sorted(a.keys()|b.keys()):
        if key not in a or key not in b:
            findings.append({'cell_id':key,'code':'H12','fields':list(a.get(key,b.get(key)).keys()),'detail':'Independent reader missing cell'})
            continue
        different=[]
        for field in fields:
            x,y=a[key][field],b[key][field]
            if figure and field=='mean_value' and all(number(v) for v in (a[key]['reading_interval_low'],a[key]['reading_interval_high'],b[key]['reading_interval_low'],b[key]['reading_interval_high'])):
                equal=max(a[key]['reading_interval_low'],b[key]['reading_interval_low'])<=min(a[key]['reading_interval_high'],b[key]['reading_interval_high'])
            else: equal=math.isclose(x,y,rel_tol=1e-8,abs_tol=1e-10) if number(x) and number(y) else x==y
            if not equal: different.append(field)
        if different: findings.append({'cell_id':key,'code':'R14','fields':different,'detail':'Blind reader disagrees'})
    return findings

def locked_rework(original,proposed,findings):
    old={r['cell_id']:r for r in original}; new={r['cell_id']:r for r in proposed}
    allowed={}
    for f in findings: allowed.setdefault(f['cell_id'],set()).update(f['fields'])
    if old.keys()!=new.keys() or len(proposed)!=len(old): raise ValueError('Rework changed cell identities')
    for key in old:
        for field in old[key]:
            if field not in allowed.get(key,set()) and old[key][field]!=new[key].get(field):
                raise ValueError('Rework changed locked field: '+key+'/'+field)
    return [copy.deepcopy(new[key]) for key in old]

def inventory_diff(inv,blind):
    def norm(x): return re.sub(r'\s+',' ',str(x).casefold()).strip()
    def key(s): return (s['physical_page'],norm(s['kind']),norm(s['table_figure_id']),norm(s.get('panel_id','')))
    a={key(s):s for s in inv['source_registry']}; b={key(s):s for s in blind['sources']}; out=[]
    arms={x['arm_id']:x['arm_label_reported'] for x in inv['treatment_arms']}
    for k in sorted(a.keys()|b.keys()):
        if k not in a or k not in b: out.append({'code':'R13','source':k,'detail':'Source census disagreement'})
        elif a[k]['include']:
            primary={(norm(c['outcome_metric']),norm(arms[c['arm_id']])) for c in a[k]['grid']}
            if ([r['physical_page'] for r in a[k]['page_regions']]!=b[k]['physical_pages'] or
                a[k]['expected_cell_count']!=b[k]['expected_cell_count'] or
                {v[0] for v in primary}!={norm(v) for v in b[k]['outcomes']} or
                {v[1] for v in primary}!={norm(v) for v in b[k]['arm_labels']}):
                out.append({'code':'R13','source':k,'detail':'Outcome/arm/grid census disagreement'})
    aa={norm(x['arm_label_reported']):x for x in inv['treatment_arms']}; bb={norm(x['arm_label_reported']):x for x in blind['arms']}
    for k in sorted(aa.keys()|bb.keys()):
        if k not in aa or k not in bb: out.append({'code':'R14','arm':k,'detail':'Arm census disagreement'})
        else:
            for field in ('independent_n','n_unit','metadata'):
                if aa[k][field]!=bb[k][field]: out.append({'code':'R14','arm':k,'field':field,'detail':'Blind design/metadata disagreement'})
    for group, field, identity in (('site_registry','sites','site_name'),('metric_registry','metrics','outcome_metric')):
        left={norm(x[identity])+norm(x.get('carbon_pool_label','')):x['metadata'] for x in inv[group]}
        right={norm(x[identity])+norm(x.get('carbon_pool_label','')):x['metadata'] for x in blind[field]}
        for key in sorted(left.keys()|right.keys()):
            if left.get(key)!=right.get(key): out.append({'code':'R14','entity':group,'identity':key,'detail':'Blind Tier-1 metadata disagreement'})
    return out
