"""Import verified Colab per-paper archives into v3.1 without repeating OCR.

Default output is advisory. --accept-user-ready records an actual user decision
to reuse transcription/layout, never an inference from hashes or model confidence.
Original PDFs, archives, and the five core tables are never modified.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import socket
import zipfile

from v3_paddle_tables import build, write_outputs, digest
from external_table_sources import export_package, read_package, PACKAGE_NAME

VERSION='ca_colab_archive_import_1'

def safe_member(name):
    p=PurePosixPath(name)
    if not name or p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name:
        raise ValueError('Unsafe archive path: '+name)
    return p

def verify_archive(path, max_bytes=4*1024**3):
    """Verify the exact member inventory, sizes, CRC and hashes before importing."""
    with zipfile.ZipFile(path) as z:
        infos=z.infolist(); names=[i.filename for i in infos]
        if len(names)!=len(set(names)):raise ValueError('Duplicate ZIP member')
        for i in infos:
            safe_member(i.filename)
            if i.is_dir() or (i.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('Linked/directory ZIP member not allowed')
        if sum(i.file_size for i in infos)>max_bytes:raise ValueError('Archive exceeds decompressed size limit')
        if z.getinfo('archive_manifest.json').file_size>16*1024**2:raise ValueError('Manifest too large')
        manifest=json.loads(z.read('archive_manifest.json'))
        if manifest.get('schema')!=1:raise ValueError('Unknown archive schema')
        members=manifest['files'];listed=[x['path'] for x in members]
        if len(listed)!=len(set(listed)) or set(names)!={*listed,'archive_manifest.json'}:
            raise ValueError('Archive inventory mismatch')
        for item in members:
            info=z.getinfo(item['path'])
            if info.file_size!=item['bytes']:raise ValueError('Archive size mismatch')
            h=hashlib.sha256()
            with z.open(info) as f:
                for chunk in iter(lambda:f.read(4*1024**2),b''):h.update(chunk)
            if h.hexdigest()!=item['sha256']:raise ValueError('Archive fingerprint mismatch: '+item['path'])
    return manifest

def read_mapping(path):
    payload=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    records=payload['records'] if isinstance(payload,dict) else payload
    mapping={}
    original_ids=set()
    for row in records:
        pid=row.get('extraction_id',row['paper_id'])
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}',pid):raise ValueError('Unsafe paper ID')
        if pid in mapping or row['paper_id'] in original_ids:raise ValueError('Duplicate paper mapping')
        if not re.fullmatch(r'[0-9a-f]{64}',row['sha256']):raise ValueError('Invalid PDF fingerprint')
        mapping[pid]=row;original_ids.add(row['paper_id'])
    return mapping

def import_archives(archives, mapping_path, output, accept_user_ready=False):
    archives,output=Path(archives).resolve(),Path(output).resolve()
    if output.exists():raise FileExistsError(output)
    if output.is_relative_to(archives):raise ValueError('Output must be outside archive inputs')
    mapping=read_mapping(mapping_path); selected={}; ignored=[]
    for path in sorted(archives.glob('*.zip')):
        with zipfile.ZipFile(path) as z:
            meta=json.loads(z.read('archive_manifest.json'))['metadata']
        if meta.get('kind')=='batch_diagnostics' or meta.get('status')=='batch_logs':
            ignored.append(path.name);continue
        pid=meta.get('paper')
        if pid not in mapping:raise ValueError('Archive paper absent from explicit input mapping: '+str(pid))
        if pid in selected:raise ValueError('Multiple attempts for paper; select intended archives explicitly: '+pid)
        manifest=verify_archive(path)
        if meta.get('source_sha256')!=mapping[pid]['sha256']:raise ValueError('Archive/PDF identity mismatch')
        required=[f'{pid}/source.pdf',f'{pid}/targets.json',f'{pid}/provenance/recognition_summary.json']
        members={x['path']:x for x in manifest['files']}
        if not all(x in members for x in required):raise ValueError('Missing required evidence files')
        if members[required[0]]['sha256']!=mapping[pid]['sha256']:raise ValueError('Archived PDF fingerprint mismatch')
        selected[pid]=(path,manifest,digest(path))
    if not selected:raise ValueError('No per-paper OCR archives')
    output.mkdir(parents=True)
    snapshots=output/'snapshot';snapshots.mkdir()
    pdfs=output/'pdfs';pdfs.mkdir()
    recognition=[];reports=[];figures=[];overlays=[];overlay_papers=set()
    reviewed=output/'archived_corrections'
    for pid,(path,archive,archive_sha) in selected.items():
        (snapshots/pid).mkdir()
        with zipfile.ZipFile(path) as z:
            targets=json.loads(z.read(f'{pid}/targets.json'))
            if targets.get('paper')!=pid or targets.get('source_sha256')!=mapping[pid]['sha256']:
                raise ValueError('Target/PDF identity mismatch')
            summary=json.loads(z.read(f'{pid}/provenance/recognition_summary.json'))
            if any(t.get('paper')!=pid for t in summary['tables']):raise ValueError('Recognition paper mismatch')
            target_ids=[t['id'] for t in targets['targets']]
            recognized_ids=[t['id'] for t in summary['tables']]
            if len(target_ids)!=len(set(target_ids)) or len(recognized_ids)!=len(set(recognized_ids)):
                raise ValueError('Duplicate target/recognition region')
            if set(recognized_ids)-set(target_ids):raise ValueError('Recognition region absent from target inventory')
            recognition.extend(summary['tables'])
            (pdfs/(pid+'.pdf')).write_bytes(z.read(f'{pid}/source.pdf'))
            (snapshots/pid/'targets.json').write_bytes(z.read(f'{pid}/targets.json'))
            members={x['path']:x for x in archive['files']}
            for target in targets['targets']:
                rid=target['id'];safe_member(rid)
                if '/' in rid or not re.fullmatch(r'[A-Za-z0-9_-]+',rid):raise ValueError('Invalid region ID')
                folder=snapshots/pid/rid;folder.mkdir()
                prefix=f'{pid}/{rid}/'
                chained=any(prefix+name in members for name in ['reviewed_content_audit.json','reviewed_structure_audit.json'])
                names=['raw_table.html'] if chained else ['raw_table.html','corrected_table.html','superscript_audit.json']
                for name in names:
                    member=f'{pid}/{rid}/{name}'
                    if member in members:(folder/name).write_bytes(z.read(member))
                if chained:
                    # Final HTML may include later content/structure corrections.
                    # Keep all original audit bytes and validate the complete
                    # chain through the existing frozen-artifact reader.
                    aliases={'raw_table.html':'selected_raw_table.html',
                             'corrected_table.html':'corrected_table.html',
                             'superscript_audit.json':'typography_audit.json',
                             'reviewed_content_audit.json':'content_audit.json',
                             'reviewed_structure_audit.json':'structure_audit.json'}
                    if any(prefix+name not in members for name in aliases):
                        raise ValueError('Incomplete archived correction chain: '+prefix)
                    base=reviewed/pid/rid;base.mkdir(parents=True)
                    for original,destination in aliases.items():
                        (base/destination).write_bytes(z.read(prefix+original))
                    overlays.append({'paper':pid,'region':rid,'source_pdf_sha256':mapping[pid]['sha256'],
                                     'pdf_page':target['pdf_page'],
                                     'selected_raw_sha256':members[prefix+'raw_table.html']['sha256'],
                                     'corrected_sha256':members[prefix+'corrected_table.html']['sha256'],
                                     'archive_sha256':archive_sha,'origin':'preserved_archive_audit_chain',
                                     'new_human_review_asserted':False})
                    overlay_papers.add(pid)
            for figure in targets.get('figures',[]):
                figures.append({'paper_id':mapping[pid]['paper_id'],'extraction_id':pid,
                                'pdf_sha256':mapping[pid]['sha256'],'archive_sha256':archive_sha,
                                'archive':str(path),'region':figure,'compiler_eligible':False,
                                'reason':'figure_inventory_only_not_validated_digitization'})
        reports.append({'paper_id':mapping[pid]['paper_id'],'extraction_id':pid,'pdf_sha256':mapping[pid]['sha256'],
                        'archive':str(path),'archive_sha256':archive_sha,'archive_status':archive['metadata'].get('status'),
                        'table_targets':len(targets['targets']),'figure_regions':len(targets.get('figures',[]))})
    (snapshots/'recognition_summary.json').write_text(json.dumps({'tables':recognition},ensure_ascii=False),encoding='utf-8')
    if overlays:
        (reviewed/'manifest.json').write_text(json.dumps(overlays,ensure_ascii=False,indent=2),encoding='utf-8')
    for report in reports:
        pid=report['extraction_id'];frozen=output/'advisory'/pid/'semantic_input/paddle_tables'
        result=build(pdfs/(pid+'.pdf'),pid,snapshots,reviewed if pid in overlay_papers else None)
        write_outputs(result,frozen)
        report.update(candidate_regions=result['summary']['candidate_regions'],fallback_regions=result['summary']['fallback_regions'])
        if accept_user_ready:
            package_dir=output/'external_packages'/pid
            export_package(frozen,package_dir,True)
            packet=read_package(package_dir/PACKAGE_NAME,pid,report['pdf_sha256'],result['pdf_pages'])
            report.update(accepted_regions=len(packet['accepted']),external_fallback_regions=len(packet['fallback']))
    if any(digest(p)!=h for p,_,h in selected.values()):raise ValueError('Archive changed during import')
    result={'format':VERSION,'mode':'user_accepted_external_sources' if accept_user_ready else 'advisory',
            'papers':reports,'missing_papers':sorted(set(mapping)-set(selected)),'ignored_batch_archives':ignored,
            'mapping_sha256':digest(mapping_path),'model_calls':0,'ocr_inference_calls':0,
            'input_files_changed':0,'source_accuracy_verified':False,'analysis_ready':False,
            'scientific_rules_changed':False,'repeat_transcription_performed':False}
    for name,data in [('import_summary.json',result),('figure_inventory.json',figures),('paper_identity_map.json',mapping)]:
        (output/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    with (output/'import_summary.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(reports[0]));writer.writeheader();writer.writerows(reports)
    return result

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--archives-dir',type=Path,required=True);ap.add_argument('--paper-manifest',type=Path,required=True)
    ap.add_argument('--output-dir',type=Path,required=True);ap.add_argument('--accept-user-ready',action='store_true')
    args=ap.parse_args()
    def blocked(*args,**kwargs):raise RuntimeError('Offline archive import prohibits network/model calls')
    socket.socket.connect=blocked;socket.create_connection=blocked
    result=import_archives(args.archives_dir,args.paper_manifest,args.output_dir,args.accept_user_ready)
    print(json.dumps({'papers':len(result['papers']),'missing':len(result['missing_papers']),'mode':result['mode'],'model_calls':0},ensure_ascii=False))

if __name__=='__main__':main()
