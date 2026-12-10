"""Source-bound table validation, with separate raw and reconciled outputs.

Neither shape agreement nor numeric-set agreement proves row/column identity.
Every comparison uses a source-hash-bound cell position. Unsupported native
glyphs block unattended correction unless explicitly visually transcribed.
"""
from pathlib import Path
import csv,hashlib,html,json,re,sys
from bs4 import BeautifulSoup

VERSION='1.4.1-source-geometry'

def canonical(value):
    value=BeautifulSoup(value,'html.parser').get_text('',strip=False)
    for a,b in [('\\mu','μ'),('\\times','×'),('\\circ','°'),('\\cdot',''),('\\,',''),('\\;',''),('\\ ',' '),('−','-'),('µ','μ')]:value=value.replace(a,b)
    value=re.sub(r'\\(?:mathrm|text|textrm|mathbf|operatorname)\s*','',value)
    return re.sub(r'[\s${}^_\\]','',value)

def parse_table(raw):
    tables=BeautifulSoup(raw,'html.parser').find_all('table')
    if len(tables)!=1:raise ValueError('Expected exactly one table')
    cells=[];occupied={};width=0
    rows=tables[0].find_all('tr')
    for ri,tr in enumerate(rows):
        ci=0
        for td in tr.find_all(['td','th'],recursive=False):
            while (ri,ci) in occupied:ci+=1
            rs,cs=int(td.get('rowspan',1)),int(td.get('colspan',1))
            if rs<1 or cs<1 or rs>1000 or cs>1000:raise ValueError('Invalid span')
            cell={'row':ri,'column':ci,'rowspan':rs,'colspan':cs,'html':td.decode_contents()}
            for dr in range(rs):
                for dc in range(cs):
                    key=ri+dr,ci+dc
                    if key in occupied:raise ValueError('Overlapping span')
                    occupied[key]=cell
            cells.append(cell);ci+=cs;width=max(width,ci)
    return {'rows':max((r for r,c in occupied),default=-1)+1,'columns':width,'cells':cells,'occupied':occupied}

def validate_source(profile,reference,pdf_hash):
    if pdf_hash!=profile['source_sha256']:raise ValueError('Source SHA256 mismatch')
    positions=set()
    for c in reference['cells']:
        for r in range(c['row'],c['row']+c['rowspan']):
            for col in range(c['column'],c['column']+c['colspan']):
                if (r,col) in positions:raise ValueError('Overlapping source cells')
                positions.add((r,col))
        if c.get('unsupported_codepoints') and c['source_status']!='visually_transcribed_header_due_to_broken_unicode_map':raise ValueError('Unsupported source glyphs require review')
        if not c.get('glyphs') and c['source_status']!='blank_requires_pixel_review':raise ValueError('No source glyph evidence')
    if len(positions)!=reference['rows']*reference['columns']:raise ValueError('Incomplete source geometry')

def check_raw(raw,reference):
    observed=parse_table(raw)
    shape=[observed['rows'],observed['columns']]
    expected=[reference['rows'],reference['columns']]
    # Shape mismatch prevents positional repair of the model output.
    if shape!=expected:return {'shape':shape,'expected_shape':expected,'structure_valid':False,'mismatches':[],'status':'review_required_shape_mismatch'}
    differences=[]
    for c in reference['cells']:
        candidate=observed['occupied'].get((c['row'],c['column']))
        actual=candidate['html'] if candidate else None
        if actual is None or canonical(actual)!=canonical(c['html']):
            differences.append({'row':c['row'],'column':c['column'],'ocr':actual,'source':c['html']})
    return {'shape':shape,'expected_shape':expected,'structure_valid':True,'mismatches':differences,'status':'source_conflicts' if differences else 'matches_reference_text'}

def reconstruct(profile,reference,tile_results,tile_attempts=None):
    """Consolidate OCR observations; the independently reviewed source stays separate."""
    candidates={};tile_checks=[]
    for tile in profile['tiles']:
        raw=tile_results.get(Path(tile['file']).stem)
        if raw is None:raise ValueError('Missing requested tile; do not declare a complete rerun')
        obs=parse_table(raw)
        shape_ok=[obs['rows'],obs['columns']]==[tile['expected_rows'],tile['expected_columns']]
        attempt=(tile_attempts or {}).get(Path(tile['file']).stem,1)
        tile_checks.append({'tile':tile['file'],'attempt':attempt,'shape':[obs['rows'],obs['columns']],'expected_shape':[tile['expected_rows'],tile['expected_columns']],'positional_binding_allowed':shape_ok})
        if not shape_ok:continue
        for (r,c),cell in obs['occupied'].items():
            key=(tile['global_rows'][r],tile['global_columns'][c])
            candidates.setdefault(key,[]).append({'tile':tile['file'],'attempt':attempt,'html':cell['html'],'anchor_row':cell['row'],'anchor_column':cell['column']})
    audit=[]
    for cell in reference['cells']:
        key=(cell['row'],cell['column']);values=candidates.get(key,[])
        matches=[v for v in values if canonical(v['html'])==canonical(cell['html'])]
        all_match=bool(values) and len(matches)==len(values)
        decision='ocr_agrees_with_source' if all_match else 'source_bound_reconstruction_review_required'
        audit.append({'row':cell['row'],'column':cell['column'],'rowspan':cell['rowspan'],'colspan':cell['colspan'],'source_html':cell['html'],'source_bbox_crop200':cell['bbox_crop200'],'source_status':cell['source_status'],'observations':values,'decision':decision,'source_value_used':True,'manual_review_status':'pending'})
    # This is explicitly a SOURCE-BOUND reconstruction, never labelled raw OCR.
    rows=[]
    for ri in range(reference['rows']):
        rows.append('<tr>'+''.join(f'<td rowspan="{c["rowspan"]}" colspan="{c["colspan"]}" data-source="{html.escape(c["source_status"])}">{c["html"]}</td>' for c in reference['cells'] if c['row']==ri)+'</tr>')
    return '<table>'+''.join(rows)+'</table>',{'guard_version':VERSION,'source_sha256':profile['source_sha256'],'tile_checks':tile_checks,'cells':audit,'source_accuracy_verified':False,'analysis_ready':False,'note':'Source geometry and visible glyph reconstruction; includes explicitly reviewed header transcriptions. Raw model outputs remain unchanged.'}

def main():
    root=Path(__file__).resolve().parents[3];out=root/'reports/ocr6_L4_repair_v141'
    inputs=out/'input_bundle';rawroot=out/'raw_results';destroot=out/'reconciled';destroot.mkdir(exist_ok=True)
    manifest=json.loads((inputs/'manifest.json').read_text(encoding='utf-8'));records=[]
    for profile in manifest['regions']:
        key=profile['key'];ref=json.loads((inputs/key/'source_grid.json').read_text(encoding='utf-8'))
        pdf=root/'reports/ocr20_L4_review_20261111/extracted'/profile['paper']/'source.pdf'
        validate_source(profile,ref,hashlib.sha256(pdf.read_bytes()).hexdigest())
        raws={};attempts={}
        for t in profile['tiles']:
            stem=Path(t['file']).stem;path=rawroot/key/stem/'raw_table.html'
            retry=out/'retry_raw_results'/key/stem/'raw_table.html'
            if retry.exists():
                if key!='A7118_p06_table_01' or stem!='tile_02':raise ValueError('Unexpected retry outside the reviewed allowlist')
                path=retry;attempts[stem]=2
            raws[stem]=path.read_text(encoding='utf-8')
        content,audit=reconstruct(profile,ref,raws,attempts);dest=destroot/key;dest.mkdir(exist_ok=True)
        (dest/'source_reconciled_table.html').write_text(content,encoding='utf-8')
        (dest/'cell_audit.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf-8')
        for cell in audit['cells']:records.append({'region':key,**cell})
    (out/'all_cell_comparisons.json').write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf-8')
    with (out/'逐项核对.csv').open('w',encoding='utf-8-sig',newline='') as f:
        cols=['region','row','column','source_html','decision','source_status','manual_review_status','observations'];w=csv.DictWriter(f,fieldnames=cols,extrasaction='ignore');w.writeheader()
        for r in records:w.writerow({**r,'observations':json.dumps(r['observations'],ensure_ascii=False)})
    print(json.dumps({'cells':len(records),'ocr_agrees':sum(r['decision']=='ocr_agrees_with_source' for r in records),'source_bound_review_required':sum(r['decision']!='ocr_agrees_with_source' for r in records)},ensure_ascii=False))

if __name__=='__main__':main()
