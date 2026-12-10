"""Archive-to-source handoff must preserve identity, evidence and opt-in reuse."""
import hashlib
import json
from pathlib import Path
import socket
import zipfile
import pytest
from test_v31_paddle_tables import source
import v3_import_ocr_archives as imp

def j(value):return json.dumps(value).encode()

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*a,**k):raise AssertionError('Network forbidden')
    monkeypatch.setattr(socket.socket,'connect',blocked)
    monkeypatch.setattr(socket,'create_connection',blocked)

def bundle(source,tmp_path,mode=None):
    pdf,snapshot=source;pid='A0001'
    targets=json.loads((snapshot/pid/'targets.json').read_text())
    targets['figures']=[{'id':'p02_figure_01','pdf_page':2,'kind':'figure','source_bbox_points':[30,25,550,150]}]
    rec=json.loads((snapshot/'recognition_summary.json').read_text())
    if mode=='zero': targets['targets']=[];rec['tables']=[]
    if mode=='failed':rec['tables'][0]['status']='failed'
    files={pid+'/source.pdf':pdf.read_bytes(),pid+'/targets.json':j(targets),pid+'/provenance/recognition_summary.json':j(rec)}
    if mode not in {'missing','zero'}:files[pid+'/p01_table_01/raw_table.html']=(snapshot/pid/'p01_table_01/raw_table.html').read_bytes()
    if mode in {'chain','chain_bad','chain_incomplete'}:
        prefix=pid+'/p01_table_01/'
        raw=files[prefix+'raw_table.html'];fixed=raw.replace(b'Wheat',b'Wheat reviewed')
        h=hashlib.sha256(raw).hexdigest();end=hashlib.sha256(fixed).hexdigest()
        files[prefix+'corrected_table.html']=fixed
        files[prefix+'superscript_audit.json']=j({'source_sha256':imp.digest(pdf),'pdf_page':1,'raw_html_sha256':h,'output_html_sha256':h})
        files[prefix+'reviewed_content_audit.json']=j({'raw_html_sha256':h,'output_html_sha256':h})
        files[prefix+'reviewed_structure_audit.json']=j({'raw_html_sha256':'0'*64 if mode=='chain_bad' else h,'output_html_sha256':end})
        if mode=='chain_incomplete':del files[prefix+'reviewed_content_audit.json']
    if mode=='unsafe':files['../escape.txt']=b'bad'
    meta={'paper':pid,'source_sha256':imp.digest(pdf),'status':'partial_failure' if mode=='failed' else 'complete'}
    manifest={'schema':1,'metadata':meta,'files':[{'path':k,'bytes':len(v),'sha256':hashlib.sha256(v).hexdigest()} for k,v in files.items()]}
    if mode=='hash':manifest['files'][-1]['sha256']='0'*64
    directory=tmp_path/'archives';directory.mkdir()
    path=directory/'paper.zip'
    with zipfile.ZipFile(path,'w') as z:
        for k,v in files.items():z.writestr(k,v)
        z.writestr('archive_manifest.json',j(manifest))
    mapping=tmp_path/'sample.json';mapping.write_bytes(j({'records':[{'paper_id':'S0123456789abcdef','extraction_id':pid,'sha256':imp.digest(pdf)}]}))
    return directory,mapping,path

def test_default_preserves_cells_and_is_advisory(source,tmp_path):
    archives,mapping,path=bundle(source,tmp_path);before=imp.digest(path)
    result=imp.import_archives(archives,mapping,tmp_path/'output')
    assert result['mode']=='advisory' and result['ocr_inference_calls']==0
    assert result['papers'][0]['paper_id']=='S0123456789abcdef'
    assert result['papers'][0]['candidate_regions']==1
    assert not (tmp_path/'output/external_packages').exists()
    frozen=json.loads((tmp_path/'output/advisory/A0001/semantic_input/paddle_tables/manifest.json').read_text())
    cells=frozen['regions'][0]['tables'][0]['cells']
    assert [c['text'] for c in cells][-6:]==['Wheat','0','12^{*}','SE','','2']
    assert imp.digest(path)==before and result['input_files_changed']==0
    figures=json.loads((tmp_path/'output/figure_inventory.json').read_text())
    assert len(figures)==1 and figures[0]['compiler_eligible'] is False

def test_accepted_package_only_when_explicit(source,tmp_path):
    archives,mapping,_=bundle(source,tmp_path)
    r=imp.import_archives(archives,mapping,tmp_path/'out',True)
    assert r['mode']=='user_accepted_external_sources' and r['papers'][0]['accepted_regions']==1
    p=json.loads((tmp_path/'out/external_packages/A0001/external_tables.json').read_text())
    assert p['acceptance']['asserted_by']=='user' and p['analysis_ready'] is False

@pytest.mark.parametrize('mode',['missing','failed','zero'])
def test_partial_and_empty_keep_explicit_coverage(source,tmp_path,mode):
    archives,mapping,_=bundle(source,tmp_path,mode)
    r=imp.import_archives(archives,mapping,tmp_path/'out')
    assert r['papers'][0]['candidate_regions']==0
    assert r['papers'][0]['fallback_regions']==(0 if mode=='zero' else 1)
    assert r['analysis_ready'] is False

@pytest.mark.parametrize('mode',['hash','unsafe'])
def test_bad_archive_fails_before_output(source,tmp_path,mode):
    archives,mapping,_=bundle(source,tmp_path,mode)
    with pytest.raises(ValueError):imp.import_archives(archives,mapping,tmp_path/'out')
    assert not (tmp_path/'out').exists()

def test_wrong_pdf_identity_rejected(source,tmp_path):
    archives,mapping,_=bundle(source,tmp_path)
    data=json.loads(mapping.read_text());data['records'][0]['sha256']='0'*64;mapping.write_bytes(j(data))
    with pytest.raises(ValueError,match='identity'):imp.import_archives(archives,mapping,tmp_path/'out')

def test_ambiguous_attempts_rejected(source,tmp_path):
    archives,mapping,path=bundle(source,tmp_path);(archives/'second.zip').write_bytes(path.read_bytes())
    with pytest.raises(ValueError,match='Multiple attempts'):imp.import_archives(archives,mapping,tmp_path/'out')

def test_existing_output_preserved(source,tmp_path):
    archives,mapping,_=bundle(source,tmp_path);out=tmp_path/'out';out.mkdir();(out/'keep.txt').write_text('keep')
    with pytest.raises(FileExistsError):imp.import_archives(archives,mapping,out)
    assert (out/'keep.txt').read_text()=='keep'

def test_missing_papers_reported_not_completed(source,tmp_path):
    archives,mapping,_=bundle(source,tmp_path)
    data=json.loads(mapping.read_text());data['records'].append({'paper_id':'S2222222222222222','extraction_id':'A0002','sha256':'2'*64});mapping.write_bytes(j(data))
    assert imp.import_archives(archives,mapping,tmp_path/'out')['missing_papers']==['A0002']

def test_archived_correction_chain_preserved_without_new_review(source,tmp_path):
    archives,mapping,path=bundle(source,tmp_path,'chain')
    imp.import_archives(archives,mapping,tmp_path/'out')
    frozen=json.loads((tmp_path/'out/advisory/A0001/semantic_input/paddle_tables/manifest.json').read_text())
    region=frozen['regions'][0]
    assert region['selection']=='reviewed_snapshot'
    assert region['reviewed_provenance']['new_human_review_asserted'] is False
    assert region['tables'][0]['cells'][-6]['text']=='Wheat reviewed'
    with zipfile.ZipFile(path) as z:
        assert (tmp_path/'out/archived_corrections/A0001/p01_table_01/structure_audit.json').read_bytes()==z.read('A0001/p01_table_01/reviewed_structure_audit.json')

@pytest.mark.parametrize('mode',['chain_bad','chain_incomplete'])
def test_invalid_correction_chain_fails(source,tmp_path,mode):
    archives,mapping,_=bundle(source,tmp_path,mode)
    with pytest.raises(ValueError,match='chain'):imp.import_archives(archives,mapping,tmp_path/'out')
