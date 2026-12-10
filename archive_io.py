"""Local-only evidence bundles and verified Drive publication. No OCR logic."""
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone
import hashlib, json, os, shutil, time, uuid, zipfile

OWNER = 'paddleocr-local-archive-v12'
CHUNK = 8 * 1024 * 1024

def utc(): return datetime.now(timezone.utc).isoformat()

def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(CHUNK),b''):h.update(b)
    return h.hexdigest()

def atomic_json(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with temp.open('w',encoding='utf-8') as f:
        json.dump(data,f,ensure_ascii=False,indent=2);f.flush()
        try:os.fsync(f.fileno())
        except OSError:pass  # Some mounted filesystems do not implement fsync.
    temp.replace(path)

def require_space(path,needed=0,reserve=2*1024**3):
    free=shutil.disk_usage(path).free
    if free < needed+reserve:raise OSError(f'Colab本地盘空间不足：可用{free/1024**3:.1f} GiB，需要为当前操作及余量保留{(needed+reserve)/1024**3:.1f} GiB。已上传的归档保留。')

def initialize_session(root):
    root=Path(root);root.mkdir(parents=True,exist_ok=False)
    atomic_json(root/'.owner.json',{'owner':OWNER,'session':root.name,'created_at':utc()})
    return root

def owned_path(path,root):
    root=Path(root).resolve();path=Path(path)
    if json.loads((root/'.owner.json').read_text(encoding='utf-8')).get('owner')!=OWNER:raise ValueError('Unrecognized local session owner')
    resolved=path.resolve()
    if resolved==root or not resolved.is_relative_to(root):raise ValueError('Refusing to remove a path outside this local session')
    current=path.absolute()
    while current!=root:
        if current.is_symlink() or (hasattr(current,'is_junction') and current.is_junction()):raise ValueError('Refusing linked local cleanup path')
        if current.parent==current:raise ValueError('Invalid cleanup ancestry')
        current=current.parent
    return resolved

def cleanup_owned(path,root):
    target=owned_path(path,root)  # Resolve and verify the exact target before deletion.
    if target.is_dir():shutil.rmtree(target)
    elif target.exists():target.unlink()

def copy_source(source,destination):
    source=Path(source);destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
    before=source.stat();temp=destination.with_suffix(destination.suffix+'.part');h=hashlib.sha256();n=0
    with source.open('rb') as src,temp.open('wb') as dst:
        for block in iter(lambda:src.read(CHUNK),b''):dst.write(block);h.update(block);n+=len(block)
    after=source.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or n!=before.st_size:raise RuntimeError('复制过程中源PDF发生变化，请重新运行：'+source.name)
    if digest(temp)!=h.hexdigest():raise RuntimeError('本地PDF复制校验失败')
    temp.replace(destination)
    return {'sha256':h.hexdigest(),'bytes':n,'original_pdf':str(source),'pdf':str(destination)}

def result_key(code,source_sha,fingerprint):
    return hashlib.sha256((code+'\n'+source_sha+'\n'+fingerprint).encode()).hexdigest()

def safe_relative(name):
    p=PurePosixPath(name)
    if not name or p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name:raise ValueError('Unsafe archive path: '+name)
    return p

def collect_files(folder,prefix):
    folder=Path(folder).resolve();items=[]
    for p in sorted(folder.rglob('*')):
        if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()):raise ValueError('Evidence bundle cannot follow linked files')
        if p.is_file():
            if not p.resolve().is_relative_to(folder):raise ValueError('Evidence file escaped its paper folder')
            name=str(PurePosixPath(prefix)/p.relative_to(folder).as_posix());safe_relative(name);items.append((p,name))
    return items

def create_bundle(items,archive,metadata,reserve=2*1024**3):
    archive=Path(archive);archive.parent.mkdir(parents=True,exist_ok=True)
    names=[name for _,name in items]
    if len(names)!=len(set(names)) or 'archive_manifest.json' in names:raise ValueError('Duplicate archive member')
    for name in names:safe_relative(name)
    size=sum(Path(p).stat().st_size for p,_ in items)
    require_space(archive.parent,size+64*1024**2,reserve)
    manifest={'schema':1,'created_at':utc(),'metadata':metadata,'files':[]}
    compressed={'.json','.jsonl','.html','.md','.csv','.txt','.py','.yaml','.yml'}
    with zipfile.ZipFile(archive,'w',allowZip64=True) as z:
        for p,name in items:
            p=Path(p);record={'path':name,'bytes':p.stat().st_size,'sha256':digest(p)}
            z.write(p,name,compress_type=zipfile.ZIP_DEFLATED if p.suffix.lower() in compressed else zipfile.ZIP_STORED,compresslevel=1)
            manifest['files'].append(record)
        z.writestr('archive_manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2),compress_type=zipfile.ZIP_DEFLATED,compresslevel=1)
    # Reading each member verifies both its hash and the ZIP CRC, before upload.
    with zipfile.ZipFile(archive) as z:
        if set(z.namelist())!={*names,'archive_manifest.json'}:raise RuntimeError('Archive inventory differs')
        for record in manifest['files']:
            h=hashlib.sha256();n=0
            with z.open(record['path']) as f:
                for block in iter(lambda:f.read(CHUNK),b''):h.update(block);n+=len(block)
            if n!=record['bytes'] or h.hexdigest()!=record['sha256']:raise RuntimeError('Archive member verification failed: '+record['path'])
    return {'sha256':digest(archive),'bytes':archive.stat().st_size,'files':len(items)}

def publish_bundle(local_zip,output_root,metadata,complete=False,copy_function=shutil.copyfile):
    """Publish unique archive, verify Drive readback, then write a completion marker."""
    start=time.perf_counter();root=Path(output_root);local_zip=Path(local_zip)
    for folder in ['archives','completed','attempts','runs']:(root/folder).mkdir(parents=True,exist_ok=True)
    sha=digest(local_zip);size=local_zip.stat().st_size;tag=metadata.get('paper','batch')
    key=metadata['key'];name=f'{tag}_{key[:16]}_{sha[:16]}.zip';final=root/'archives'/name
    temp=root/'archives'/(name+'.'+uuid.uuid4().hex+'.uploading')
    upload_start=time.perf_counter();copy_function(local_zip,temp);upload_seconds=time.perf_counter()-upload_start
    verify_start=time.perf_counter()
    if temp.stat().st_size!=size or digest(temp)!=sha:raise RuntimeError('Drive临时归档回读校验失败；未登记完成，保留本地证据。')
    # Existing archives are immutable. A same-name archive is only reused if identical.
    if final.exists():
        if final.stat().st_size!=size or digest(final)!=sha:raise RuntimeError('Archive name conflict; existing archive preserved')
        temp.unlink()
    else:temp.rename(final)
    if final.stat().st_size!=size or digest(final)!=sha:raise RuntimeError('Drive最终归档回读校验失败；未登记完成，保留本地证据。')
    verified_at=utc();receipt={**metadata,'schema':1,'status':'complete' if complete else metadata.get('status','partial_failure'),'archive':'archives/'+name,'archive_sha256':sha,'archive_bytes':size,'verified_at':verified_at,'verification':'mounted_drive_file_readback_sha256','upload_seconds':upload_seconds,'verify_seconds':time.perf_counter()-verify_start,'publication_seconds':time.perf_counter()-start,'source_accuracy_verified':False,'analysis_ready':False}
    attempt=root/'attempts'/(key+'_'+uuid.uuid4().hex+'.json');atomic_json(attempt,receipt)
    if json.loads(attempt.read_text(encoding='utf-8'))!=receipt:raise RuntimeError('Drive归档回执校验失败；保留本地证据。')
    if complete:
        marker=root/'completed'/(key+'.json');atomic_json(marker,receipt)
        if json.loads(marker.read_text(encoding='utf-8'))!=receipt:raise RuntimeError('Drive完成记录回读失败；保留本地证据。')
    return receipt

def verified_completion(root,key,source_sha,fingerprint):
    root=Path(root);marker=root/'completed'/(key+'.json')
    if not marker.exists():return None
    try:
        r=json.loads(marker.read_text(encoding='utf-8'))
        if r.get('key')!=key or r.get('status')!='complete' or r.get('source_sha256')!=source_sha or r.get('processing_fingerprint')!=fingerprint:return None
        rel=safe_relative(r['archive'])
        if rel.parts[0]!='archives' or len(rel.parts)!=2:return None
        archive=root/rel.as_posix()
        if not archive.is_file() or archive.stat().st_size!=r['archive_bytes'] or digest(archive)!=r['archive_sha256']:return None
        return r
    except (OSError,ValueError,KeyError,TypeError):return None
