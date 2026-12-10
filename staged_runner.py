"""Bounded local batches, paper-level verified archives, conservative resume."""
from pathlib import Path
from datetime import datetime, timezone
import argparse, hashlib, html, importlib.metadata, json, os, re, shutil, subprocess, sys, time, traceback
import archive_io as aio
import run_vl_tables as engine

VERSION='local-archive-1.3.0-pilot20'
CODE_FILES=['run_vl_tables.py', 'table_superscript_guard.py', 'typography_v1.py', 'verified_glyphs.json', 'content_guard.py', 'reviewed_content_fixes.json', 'structure_guard.py', 'reviewed_structure_fixes.json', 'archive_io.py', 'staged_runner.py', 'benchmark_support.py', 't4_reference.json']
PACKAGES=['paddleocr','paddlex','paddlepaddle-gpu','sentencepiece','protobuf','pymupdf','openpyxl','beautifulsoup4','Pillow']

def load(p):return json.loads(Path(p).read_text(encoding='utf-8'))

def fingerprint(config):
    spec={k:config.get(k) for k in ['dpi','max_pixels','max_new_tokens','superscript_guard','reviewed_content_fixes','reviewed_structure_fixes','page_filter']}
    spec.update(model_assets=engine.MODEL_ASSETS,versions=config['versions'],code_sha256=config['code_sha256'],pipeline='PaddleOCR-VL-1.6-tables-plus-figure-inventory')
    spec['benchmark_hardware']=config.get('benchmark_hardware')
    value=hashlib.sha256(json.dumps(spec,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return value,spec

def validate_paths(config):
    local=Path(config['local_session_dir']).resolve();drive=Path(config['output_root']).resolve();inputs=Path(config['root']).resolve()/'input_pdfs'
    if local==drive or local.is_relative_to(drive) or drive.is_relative_to(local):raise ValueError('本地处理目录与Drive输出目录必须分开')
    if local.is_relative_to(Path(config['root']).resolve()):raise ValueError('本地处理目录不能位于Drive项目目录')
    if not inputs.is_dir():raise ValueError('未找到input_pdfs输入目录')
    for key in ['batch_papers','batch_max_pages','batch_max_input_bytes']:
        if not isinstance(config[key],int) or config[key]<1:raise ValueError('Invalid batch bound: '+key)
    if config['minimum_free_bytes']<0:raise ValueError('Invalid free-space reserve')
    return local,drive,inputs

def select_inputs(directory,paper_codes):
    selected=[];codes=set()
    for path in sorted(Path(directory).glob('*.pdf')):
        match=re.search(r'A\d{4}',path.name)
        if not match or (paper_codes and match[0] not in paper_codes):continue
        if match[0] in codes:raise ValueError('同一文章编号对应多个PDF：'+match[0])
        if path.is_symlink():raise ValueError('输入PDF不应是符号链接：'+path.name)
        codes.add(match[0]);selected.append((match[0],path))
    if not selected:raise ValueError('没有找到所选PDF')
    if paper_codes and set(paper_codes)!=codes:raise ValueError('部分指定论文未找到')
    return selected

def stage_batches(selected,config,on_skip):
    """Stage only a bounded batch; one look-ahead PDF may be held for page counting."""
    import pymupdf
    session=Path(config['local_session_dir']);folder=session/'inputs';folder.mkdir(exist_ok=True)
    batch=[];total_bytes=total_pages=0
    for code,path in selected:
        input_bytes=path.stat().st_size
        if input_bytes>config['batch_max_input_bytes']:raise ValueError(code+'单篇PDF超过批次输入体积上限，请调整BATCH_MAX_INPUT_MB')
        if batch and (len(batch)>=config['batch_papers'] or total_bytes+input_bytes>config['batch_max_input_bytes']):
            yield batch;batch=[];total_bytes=total_pages=0
        aio.require_space(session,input_bytes*2,config['minimum_free_bytes'])
        started=time.perf_counter();source={'code':code,**aio.copy_source(path,folder/(code+'.pdf'))}
        source['copy_and_verify_seconds']=time.perf_counter()-started
        with pymupdf.open(source['pdf']) as doc:source['pages']=len(doc)
        source['result_key']=aio.result_key(code,source['sha256'],config['processing_fingerprint'])
        if config.get('resume',True):
            existing=aio.verified_completion(config['output_root'],source['result_key'],source['sha256'],config['processing_fingerprint'])
            if existing:
                on_skip(source,existing);aio.cleanup_owned(source['pdf'],session);continue
        if source['pages']>config['batch_max_pages']:raise ValueError(code+'单篇页数超过批次页数上限，请调整BATCH_MAX_PAGES')
        if batch and total_pages+source['pages']>config['batch_max_pages']:
            yield batch;batch=[];total_bytes=total_pages=0
        batch.append(source);total_bytes+=source['bytes'];total_pages+=source['pages']
    if batch:yield batch

def write_paper_index(pdir,source,manifest,entries):
    esc=html.escape;blocks=[];by_id={e['id']:e for e in entries}
    for target in manifest['targets']:
        e=by_id[target['id']];ident=target['id'];img=Path(target['crop_file']).relative_to(pdir).as_posix()
        links=[]
        for name,label in [('raw_preview.html','模型原始结果'),('corrected_preview.html','来源校正副本'),('raw_table.xlsx','原始Excel'),('corrected_table.xlsx','修正Excel')]:
            if (pdir/ident/name).is_file():links.append(f'<a href="{ident}/{name}">{label}</a>')
        result='corrected_preview.html' if (pdir/ident/'corrected_preview.html').exists() else 'raw_preview.html'
        view=f'<iframe loading="lazy" title="{esc(ident)}识别结果" src="{ident}/{result}"></iframe>' if (pdir/ident/result).exists() else '<p>该区域识别失败，原始文件与错误日志保留在对应目录。</p>'
        blocks.append(f'<section><h2>PDF第{target["pdf_page"]}页 · {esc(ident)}</h2><p>运行状态：{esc(e["status"])}；识别耗时：{e.get("predict_seconds",0):.2f}秒。'+ ' · '.join(links)+f'</p><div class="compare"><div><h3>输入裁图</h3><a href="{esc(img)}"><img loading="lazy" src="{esc(img)}" alt="原PDF表格裁图"></a></div><div><h3>识别结果</h3>{view}</div></div></section>')
    if not blocks:blocks=['<section><p>未检测到表格区域，请对照原PDF确认是否漏检。运行完成不代表该文献没有表格。</p></section>']
    content='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(source['code'])+'表格结果</title><style>body{font:16px/1.7 system-ui;margin:25px;color:#203247}section{border-top:1px solid #ccd6e0;padding:15px 0}.compare{display:grid;grid-template-columns:1fr 1fr;gap:20px}.compare>div{min-width:0}img{width:100%;height:auto}iframe{width:100%;height:600px;border:1px solid #ccd6e0}a{color:#155b9b}@media(max-width:800px){.compare{grid-template-columns:1fr}}</style><h1>'+esc(source['code'])+' 原表与提取结果</h1><p><a href="source.pdf">原始PDF</a> · <a href="provenance/paper_summary.json">来源与运行记录</a></p><p>完整解压ZIP后打开本文件。原图、原始模型输出、修正副本和审计证据分别保留。处理成功不等于原文准确性认证。</p>'+''.join(blocks)+'</html>'
    (pdir/'打开查看_表格结果.html').write_text(content,encoding='utf-8')

def paper_callback(config):
    run=Path(config['run_dir']);session=Path(config['local_session_dir']);published=[]
    def finish(source,manifest,entries,model_load_seconds):
        started=time.perf_counter();code=source['code'];pdir=run/code
        ids=[t['id'] for t in manifest['targets']];actual=[e['id'] for e in entries]
        expected_pages=[n for n in range(1,source['pages']+1) if not config.get('page_filter') or n in config['page_filter']]
        actual_pages=[p['pdf_page'] for p in manifest['pages']]
        complete=(len(ids)==len(set(ids)) and ids==actual and actual_pages==expected_pages and manifest['source_sha256']==source['sha256'] and all(e['status']=='success' for e in entries))
        if aio.digest(source['pdf'])!=source['sha256']:raise RuntimeError('本地来源PDF发生变化，停止归档与完成登记')
        for page in actual_pages:
            complete=complete and (pdir/f'page_{page:02d}'/'page.png').is_file() and (pdir/f'page_{page:02d}'/'layout.json').is_file()
        for entry in entries:
            td=pdir/entry['id'];required=['raw_result.json','raw_result.md','raw_table.html','raw_table_cells.json','raw_table.xlsx','raw_preview.html']
            if config['superscript_guard']:required+=['superscript_audit.json']
            if config.get('reviewed_content_fixes'):required+=['reviewed_content_audit.json']
            if config.get('reviewed_structure_fixes'):required+=['reviewed_structure_audit.json']
            if config['superscript_guard'] or config.get('reviewed_content_fixes') or config.get('reviewed_structure_fixes'):required+=['corrected_table.html','corrected_table_cells.json','corrected_table.xlsx','corrected_preview.html']
            if not all((td/name).is_file() for name in required) or not list(td.glob('raw_table*.csv')):complete=False
            if 'corrected_table.html' in required and not list(td.glob('corrected_table*.csv')):complete=False
            if (td/'raw_table.html').is_file() and aio.digest(td/'raw_table.html')!=entry.get('raw_html_sha256'):complete=False
            for name in ['crop_file','raw_crop_file']:
                crop=Path(entry[name]).resolve()
                if not crop.is_relative_to(pdir.resolve()) or not crop.is_file():complete=False
        status='complete' if complete else 'partial_failure'
        metadata={'paper':code,'key':source['result_key'],'source_sha256':source['sha256'],'processing_fingerprint':config['processing_fingerprint'],'original_pdf':source['original_pdf'],'run_id':config['run_id'],'batch':config['batch_number'],'status':status,'pages':source['pages'],'table_count':len(ids),'successful_tables':sum(e['status']=='success' for e in entries),'coverage_review_required':not ids,'sum_predict_seconds':sum(e.get('predict_seconds',0) for e in entries),'pipeline_version':VERSION}
        provenance=pdir/'provenance';provenance.mkdir(exist_ok=True)
        aio.atomic_json(provenance/'paper_summary.json',{**metadata,'source':source,'source_accuracy_verified':False,'analysis_ready':False,'archive_view':'解压后打开本篇目录中的 打开查看_表格结果.html','relative_crop_files':{t['id']:Path(t['crop_file']).relative_to(pdir).as_posix() for t in manifest['targets']}})
        aio.atomic_json(provenance/'recognition_summary.json',{'phase':'recognize','model_load_seconds':model_load_seconds,'tables':entries})
        aio.atomic_json(provenance/'model_runtime.json',config.get('model_runtime',{}))
        aio.atomic_json(provenance/'processing_spec.json',config['processing_spec'])
        aio.atomic_json(provenance/'batch_config.json',config)
        if (run/'effective_pipeline.yaml').exists():shutil.copyfile(run/'effective_pipeline.yaml',provenance/'effective_pipeline.yaml')
        shutil.copyfile(session/'requirements-freeze.txt',provenance/'requirements-freeze.txt')
        code_dir=provenance/'code';code_dir.mkdir(exist_ok=True)
        for name in CODE_FILES:shutil.copyfile(Path(__file__).with_name(name),code_dir/name)
        write_paper_index(pdir,source,manifest,entries)
        items=aio.collect_files(pdir,code)+[(Path(source['pdf']),code+'/source.pdf')]
        archive=session/'packages'/(code+'_'+source['result_key'][:16]+'.zip')
        build_start=time.perf_counter();bundle=aio.create_bundle(items,archive,metadata,reserve=config['minimum_free_bytes'])
        metadata.update(archive_build_verify_seconds=time.perf_counter()-build_start,evidence_files=bundle['files'],copy_and_verify_seconds=source['copy_and_verify_seconds'])
        receipt=aio.publish_bundle(archive,config['output_root'],metadata,complete=complete)
        published.append(receipt)
        with (run/'paper_receipts.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(receipt,ensure_ascii=False)+'\n')
        aio.atomic_json(Path(config['output_root'])/'runs'/config['run_id']/'progress.json',{'stage':'paper_archived','batch':config['batch_number'],'papers_archived_in_batch':len(published),'papers_done_before_batch':config['papers_done_before_batch'],'total_selected':config['total_selected'],'last_paper':code,'last_paper_status':status,'archive':receipt['archive'],'updated_at':aio.utc()})
        print('PAPER_ARCHIVED',code,status,'回读校验通过',receipt['archive'],round(time.perf_counter()-started,2),'秒',flush=True)
        if config.get('cleanup_local',True):
            # Publication and its receipt must succeed before any temporary evidence is removed.
            aio.cleanup_owned(pdir,session);aio.cleanup_owned(source['pdf'],session);aio.cleanup_owned(archive,session)
    return finish

def publish_batch_diagnostics(config,phases):
    run=Path(config['run_dir']);session=Path(config['local_session_dir'])
    aio.atomic_json(run/'phase_summaries.json',phases)
    name=f'batch_{config["batch_number"]:04d}';key=hashlib.sha256((config['run_id']+'\n'+name).encode()).hexdigest()
    metadata={'paper':name,'key':key,'run_id':config['run_id'],'batch':config['batch_number'],'kind':'batch_diagnostics','status':'batch_logs','phases':phases}
    metadata['model_runtime']=load(run/'model_runtime.json') if (run/'model_runtime.json').exists() else None
    local=session/'packages'/(name+'.zip');aio.create_bundle(aio.collect_files(run,name),local,metadata,reserve=config['minimum_free_bytes'])
    receipt=aio.publish_bundle(local,config['output_root'],metadata,complete=False)
    if config.get('cleanup_local',True):aio.cleanup_owned(local,session)
    return receipt

def write_run_summary(config,records,diagnostics,error=None):
    counts={'selected':config['total_selected'],'verified_complete':sum(r['status']=='complete' for r in records),'reused':sum(r.get('reused',False) for r in records),'partial_failure':sum(r['status']!='complete' for r in records)}
    state={'version':VERSION,'run_id':config['run_id'],'status':'failed' if error else 'complete' if counts['verified_complete']==counts['selected'] else 'partial_failure','counts':counts,'error':error,'papers':records,'batch_diagnostics':diagnostics,'source_accuracy_verified':False,'analysis_ready':False,'updated_at':aio.utc()}
    from benchmark_support import benchmark_summary
    state['benchmark']=benchmark_summary(config,records,diagnostics,error)
    destination=Path(config['output_root'])/'runs'/config['run_id'];aio.atomic_json(destination/'summary.json',state)
    aio.atomic_json(destination/'benchmark_summary.json',state['benchmark'])
    cards=[]
    for r in records:
        archive='../../'+r['archive'];label='已校验归档，复用' if r.get('reused') else '已校验归档' if r['status']=='complete' else '部分失败，证据已归档'
        cards.append(f'<tr><td>{html.escape(r["paper"])}</td><td>{r["table_count"]}</td><td>{label}</td><td><a href="{html.escape(archive,quote=True)}">下载ZIP</a></td></tr>')
    page='<!doctype html><meta charset="utf-8"><title>表格归档运行结果</title><style>body{font:16px/1.7 system-ui;margin:30px}table{border-collapse:collapse}td,th{border:1px solid #ccd;padding:10px}</style><h1>表格归档运行结果</h1><p>每篇ZIP含原PDF、整页图、裁图、原始输出、修正输出及审计记录。下载并完整解压后，打开该篇目录中的“打开查看_表格结果.html”。运行状态不代表数据准确性。</p><p>'+html.escape(json.dumps(counts,ensure_ascii=False))+'</p><table><tr><th>论文</th><th>表格区域</th><th>状态</th><th>归档</th></tr>'+''.join(cards)+'</table>'
    (destination/'打开查看_归档结果.html').write_text(page,encoding='utf-8')
    return state

def execute(config):
    started=time.perf_counter();config['run_timings']={}
    local,drive,inputs=validate_paths(config)
    selected=select_inputs(inputs,config.get('paper_codes',[]));config['total_selected']=len(selected)
    aio.initialize_session(local);config['local_session_dir']=str(local)
    for folder in ['packages','batches']:(local/folder).mkdir()
    drive.mkdir(parents=True,exist_ok=True);(drive/'runs'/config['run_id']).mkdir(parents=True,exist_ok=False)
    config['versions']={p:importlib.metadata.version(p) for p in PACKAGES};config['python']=sys.version
    config['code_sha256']={name:aio.digest(Path(__file__).with_name(name)) for name in CODE_FILES}
    config['processing_fingerprint'],config['processing_spec']=fingerprint(config)
    (local/'requirements-freeze.txt').write_text(subprocess.check_output([sys.executable,'-m','pip','freeze'],text=True),encoding='utf-8')
    aio.atomic_json(local/'session_config.json',config);aio.atomic_json(drive/'runs'/config['run_id']/'run_config.json',config)
    records=[];diagnostics=[];prepared=False;error=None
    def skipped(source,receipt):
        records.append({**receipt,'reused':True});print('SKIP_VERIFIED',source['code'],'已完成归档通过回读校验，跳过识别',flush=True)
    try:
        for number,papers in enumerate(stage_batches(selected,config,skipped),1):
            if not prepared:
                initialization_started=time.perf_counter()
                import paddle
                if not paddle.is_compiled_with_cuda() or paddle.device.cuda.device_count()<1:raise RuntimeError('请选择Colab GPU运行时')
                if config.get('benchmark_hardware'):
                    from benchmark_support import gpu_identity
                    if gpu_identity()!=config['benchmark_hardware']:raise RuntimeError('GPU与设置单元格记录不一致，请重新运行全部单元格。')
                config['run_timings']['paddle_initialization_seconds']=time.perf_counter()-initialization_started
                prepare_started=time.perf_counter()
                config['models']=engine.prepare_models(Path(config['model_root']))
                config['run_timings']['model_prepare_seconds']=time.perf_counter()-prepare_started
                config['gpu_inventory']=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total,driver_version','--format=csv,noheader'],text=True).strip()
                prepared=True
            run=local/'batches'/f'batch_{number:04d}';run.mkdir()
            cfg={**config,'batch_number':number,'papers':papers,'run_dir':str(run),'papers_done_before_batch':len(records)}
            path=run/'batch_config.json';aio.atomic_json(path,cfg);phases={};phase_error=None
            print('BATCH_START',number,len(papers),'篇',sum(p['pages'] for p in papers),'页；输入和中间结果均在Colab本地盘',flush=True)
            try:
                for phase in ['scan','recognize']:
                    pd=run/('phase_'+phase);pd.mkdir()
                    phases[phase]=engine.monitor_worker([sys.executable,'-u',__file__,'--config',str(path),'--phase',phase],pd)
                    if phases[phase]['exit_code']!=0:raise RuntimeError(f'第{number}批 {phase} 阶段失败，已完成论文的归档保持有效')
            except Exception as exc:phase_error=exc
            receipt_file=run/'paper_receipts.jsonl'
            if receipt_file.exists():records.extend(json.loads(line) for line in receipt_file.read_text(encoding='utf-8').splitlines() if line.strip())
            try:diagnostics.append(publish_batch_diagnostics(cfg,phases))
            except Exception as exc:
                if phase_error is None:phase_error=exc
                print('批次日志上传失败，保留Colab本地目录：',run,repr(exc),flush=True)
            if phase_error:raise phase_error
            if config.get('cleanup_local',True):aio.cleanup_owned(run,local)
    except Exception:
        error=traceback.format_exc();print(error,flush=True)
    finally:
        config['run_timings']['runner_wall_before_final_summary_seconds']=time.perf_counter()-started
        state=write_run_summary(config,records,diagnostics,error)
        print('ARCHIVE_RUN_STATUS',json.dumps(state['counts'],ensure_ascii=False),'状态',state['status'],flush=True)
        print('Drive归档目录：',drive/'archives',flush=True)
        print('本次运行汇总：',drive/'runs'/config['run_id'],flush=True)
    if error:raise RuntimeError('运行未全部完成；修复问题后重新运行，已完成且校验一致的论文将自动跳过。')
    return state

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True);parser.add_argument('--phase',choices=['scan','recognize']);args=parser.parse_args()
    os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True');os.environ.setdefault('PADDLE_PDX_MODEL_SOURCE','BOS')
    cfg=load(args.config)
    if args.phase=='scan':engine.scan(cfg)
    elif args.phase=='recognize':engine.recognize(cfg,on_paper_complete=paper_callback(cfg))
    else:execute(cfg)
