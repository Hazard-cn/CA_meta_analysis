"""Isolated patched SCORE2 v3. Frozen score_dev30.py remains byte-identical.

The function namespace is cloned so globals bind to this scorer, not a mutable
monkeypatch of the shared scorer. No baseline output is ever overwritten.
"""
import types
from pathlib import Path
from . import score_dev30 as frozen
from .checks import units
from .rescope_article import norm

def scorer(version='v3'):
    source=Path(frozen.__file__).read_text(encoding='utf8')
    module=types.ModuleType('extraction_v6._isolated_'+version);module.__package__='extraction_v6';module.__file__=frozen.__file__
    if version=='v3':
        source=source.replace("MATCHER_VERSION='score2-free-text-v2'","MATCHER_VERSION='score3-pairing-ocr-v1'")
        source=source.replace("for i in candidates:candidate_edges[i].append(rid)","for i in candidates:\n            if allrefs[rid].get('included') or allrefs[rid].get('invalid'):candidate_edges[i].append(rid)")
        source=source.replace("reverse=Counter(i for candidates in initial.values() for i in candidates)","reverse=Counter(i for rid,candidates in initial.items() if allrefs[rid].get('included') or allrefs[rid].get('invalid') for i in candidates)")
    exec(compile(source,frozen.__file__+':'+version,'exec'),module.__dict__)
    if version=='frozen':
        # Freeze the scorer's transitive unit converter too; assembly unit fixes
        # must not leak into the pure assembly arm of the 2x2 experiment.
        path=Path('D:/CA_meta_analysis/reports/pairing_ocr_20261205/runs/code_before/checks.py')
        checks=types.ModuleType('extraction_v6._frozen_checks');checks.__package__='extraction_v6'
        exec(compile(path.read_text(encoding='utf8'),str(path),'exec'),checks.__dict__);module.units=checks.units
        return module
    original=module.descriptor
    def descriptor(pair):
        p=dict(pair)
        if p.get('outcome_domain')=='MBC':
            rawunit=p.get('unit_standard') or p.get('treatment_unit_raw') or p.get('unit') or ''
            standard=units('MBC','mbc_concentration',rawunit)[0]
            if standard:p['outcome_metric']='mbc_stock' if '/ha' in standard else 'mbc_concentration'
        if p.get('carbon_pool') in ('bulk','whole_soil','total_soc'):p['carbon_pool']='bulk_soil'
        result=original(p)
        if result['carbon_pool']=='bulk_soil':result['carbon_pool_label']=''
        agg=norm(result['aggregation_basis'])
        # Author multiyear means remain multiyear. Map the reference's explicit
        # average/mean wording to that class; never coerce a single-year cell.
        year=norm(result['year_or_season'])
        if agg in ('multi year mean','multi-year mean') or ('mean' in agg and 'year' in agg) or ('average' in year or 'mean' in year) and len(set(__import__('re').findall(r'\b(?:19|20)\d{2}\b',year)))>1:
            result['aggregation_basis']='multi_year_mean'
        return result
    module.descriptor=descriptor
    return module

def classifier_v3():
    from . import rescope_article
    from .comparisons import weed_substitution
    source=Path(rescope_article.__file__).read_text(encoding='utf8')
    source=source.replace('material = extras',"material = [k for k in extras if k!='weed_control_method' or not weed_substitution(a['extra'][k], b['extra'][k])]")
    source=source.replace("if extras or set(comp['other_differences'])", "if material or set(comp['other_differences'])")
    module=types.ModuleType('extraction_v6._scope_v3');module.__package__='extraction_v6';module.__file__=rescope_article.__file__
    exec(compile(source,rescope_article.__file__+':v3','exec'),module.__dict__)
    module.weed_substitution=weed_substitution;module.shared=scorer('v3')
    return module
