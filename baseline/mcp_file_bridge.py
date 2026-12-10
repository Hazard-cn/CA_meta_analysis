"""Authenticated Jupyter file transport for an MCP-owned Colab runtime.

The connection file is temporary and excluded from all reports/archives. Never log it.
This process does no browser control and starts no remote kernels or GPU jobs.
"""
from pathlib import Path
import argparse,json,hashlib,time,zipfile,base64,requests,urllib.parse,shutil
from datetime import datetime,timezone
from atomic_files import replace_with_retry


def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def digest(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(4*1024**2),b''):h.update(b)
    return h.hexdigest()
def save(p,d):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix(p.suffix+'.tmp')
    tmp.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding='utf-8');replace_with_retry(tmp,p)


class Transport:
    def __init__(self,connection):self.connection=Path(connection);self.http=requests.Session()
    def request(self,method,path,**kw):
        attempts=int(kw.pop('transport_attempts',6));timeout=kw.pop('transport_timeout',(30,300))
        if not 1<=attempts<=6:raise ValueError('invalid bounded transport attempt count')
        for attempt in range(attempts):
            c=read(self.connection);url=c['url'].rstrip('/')+'/'+path.lstrip('/')
            headers={'X-Colab-Runtime-Proxy-Token':c['token']}
            try:
                r=self.http.request(method,url,headers=headers,timeout=timeout,**kw)
                if r.status_code in (401,403,429,500,502,503,504):
                    print(json.dumps({'transport_retry_status':r.status_code,'attempt':attempt+1}),flush=True);time.sleep(min(60,5*2**attempt));continue
                if r.status_code==404:return None
                if not r.ok:raise RuntimeError('runtime file transport HTTP '+str(r.status_code))
                return r
            except requests.RequestException:
                if attempt==attempts-1:raise RuntimeError('runtime file transport connection failed') from None
                time.sleep(min(60,5*2**attempt))
        raise RuntimeError('runtime authentication/transport unavailable; refresh MCP connection and resume')
    def path(self,p):return urllib.parse.quote(str(p).replace('\\','/'),safe='/')
    def mkdir(self,p):
        return self.request('PUT','api/contents/'+self.path(p),json={'type':'directory'})
    def put_bytes(self,p,data):
        return self.request('PUT','api/contents/'+self.path(p),json={'type':'file','format':'base64','content':base64.b64encode(data).decode()})
    def put_file(self,p,source):
        total=Path(source).stat().st_size;size=8*1024**2;chunk=1;sent=0
        with Path(source).open('rb') as f:
            while data:=f.read(size):
                sent+=len(data);body={'type':'file','format':'base64','content':base64.b64encode(data).decode()}
                if total>size:body['chunk']=-1 if sent==total else chunk
                # Repeating a chunk after uncertain connection failure could append twice.
                # The remote SHA gate detects this and refuses consumption.
                self.request('PUT','api/contents/'+self.path(p),json=body);chunk+=1
    def get_json(self,p):
        r=self.request('GET','files/'+self.path(p))
        return None if r is None else r.json()
    def download(self,p,destination):
        r=self.request('GET','files/'+self.path(p),stream=True)
        if r is None:raise RuntimeError('expected remote archive missing')
        destination=Path(destination);tmp=destination.with_suffix(destination.suffix+'.partial')
        with tmp.open('wb') as f:
            for b in r.iter_content(4*1024**2):f.write(b)
        tmp.replace(destination)


def build_input(batch,local_rows,dest):
    rows=[local_rows[s] for s in batch['source_sha256']];selected=[];sums={}
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as z:
        for r in rows:
            p=Path(r['local_path']);assert digest(p)==r['sha256'];code='S'+r['sha256'][:16];name='pdfs/'+code+'.pdf'
            z.write(p,name);sums[name]=r['sha256'];selected.append({k:v for k,v in r.items() if k!='local_path'}|{'code':code,'pdf':name})
        m=json.dumps({'selected':selected,'max_papers':20,'allow_full_corpus':True,'excluded_sha256':[]},ensure_ascii=False,indent=2).encode()
        z.writestr('sample_manifest.json',m);sums['sample_manifest.json']=hashlib.sha256(m).hexdigest()
        z.writestr('SHA256SUMS.json',json.dumps(sums,ensure_ascii=False,indent=2))
    return digest(dest)


def verify_archive(path,ready,batch):
    if digest(path)!=ready['archive_sha256']:raise ValueError('downloaded archive SHA mismatch')
    with zipfile.ZipFile(path) as z:
        if z.testzip():raise ValueError('downloaded archive CRC mismatch')
        receipt=json.loads(z.read('batch_receipt.json'))
        if receipt['source_sha256']!=batch['source_sha256'] or receipt['artifact_hashes']!=ready['artifact_hashes']:raise ValueError('archive identity mismatch')
        for name,expected in receipt['artifact_hashes'].items():
            h=hashlib.sha256()
            with z.open(name) as f:
                for b in iter(lambda:f.read(4*1024**2),b''):h.update(b)
            if h.hexdigest()!=expected:raise ValueError('archive member hash mismatch')
    return {'batch':batch['id'],'source_sha256':batch['source_sha256'],'archive_sha256':ready['archive_sha256'],
        'local_archive_verified':True,'artifact_count':len(receipt['artifact_hashes']),'status':receipt['status'],
        'verified_utc':datetime.now(timezone.utc).isoformat(),'source_accuracy_verified':False,'analysis_ready':False}


def materialize_results(archive,destination):
    """Expose the verified result tree without changing archived model outputs."""
    destination=Path(destination).resolve()
    with zipfile.ZipFile(archive) as z:
        receipt=json.loads(z.read('batch_receipt.json'));sums=receipt['artifact_hashes']
        missing=[n for n in sums if not (destination/n).exists()]
        required=sum(z.getinfo(n).file_size for n in missing)+2*1024**3
        if shutil.disk_usage(destination).free<required:raise RuntimeError('Insufficient local space for verified results; archive retained')
        for name,expected in sums.items():
            p=(destination/name).resolve()
            if not p.is_relative_to(destination):raise ValueError('unsafe archived output path')
            if p.exists():
                if digest(p)!=expected:raise ValueError('existing result differs; preserve it for review')
                continue
            p.parent.mkdir(parents=True,exist_ok=True);temp=p.with_suffix(p.suffix+'.partial')
            with z.open(name) as src,temp.open('wb') as dst:shutil.copyfileobj(src,dst)
            if digest(temp)!=expected:raise ValueError('materialized result hash mismatch')
            temp.replace(p)
    save(destination/'local_result_index.json',{'archive':str(Path(archive).resolve()),'results':str(destination/'results'),
        'source_sha256':receipt['source_sha256'],'artifact_count':len(sums),'materialized_hashes_verified':True,
        'raw_model_files_modified':False,'source_accuracy_verified':False,'analysis_ready':False})
    from post_archive_quality import archive_quality
    archive_quality(destination)


def observe_runtime_status(status,missing_since,now,grace=120):
    """An absent runtime status must not look like fresh, healthy transport."""
    if status is not None:return None
    start=now if missing_since is None else missing_since
    if now-start>=grace:
        raise RuntimeError('Runtime status unavailable; verify MCP runtime before resuming')
    return start


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--connection',type=Path,required=True);ap.add_argument('--bundle-root',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True);ap.add_argument('--remote-root',default='content/ocr_v190_mcp');ap.add_argument('--bootstrap-only',action='store_true')
    ap.add_argument('--max-new-batches',type=int,default=0);a=ap.parse_args()
    t=Transport(a.connection);root=a.remote_root;plan=read(a.bundle_root/'code/mcp_plan.json')
    rows={r['sha256']:r for r in read(a.bundle_root/'local_transport_manifest.json')['papers']}
    a.output.mkdir(parents=True,exist_ok=True);(a.output/'inputs').mkdir(exist_ok=True);(a.output/'batches').mkdir(exist_ok=True)
    t.mkdir(root);t.put_file(root+'/code.zip',a.bundle_root/'OCR_v190_Colab_MCP.zip')
    print(json.dumps({'bootstrap_uploaded':True,'code_zip_sha256':digest(a.bundle_root/'OCR_v190_Colab_MCP.zip')}),flush=True)
    if a.bootstrap_only:return
    for sub in ['inbox','outbox','acks']:t.mkdir(root+'/'+sub)
    completed=[];last_status=None;new_count=0;missing_since=None
    for batch in plan['batches']:
        ident=batch['id'];local=a.output/'batches'/ident;local.mkdir(exist_ok=True);archive=local/'results.zip';verified=local/'verified.json'
        if verified.exists():
            ack=read(verified)
            if not archive.exists() or digest(archive)!=ack['archive_sha256'] or ack['source_sha256']!=batch['source_sha256']:raise ValueError('existing local archive mismatch')
            if ack['status']!='complete':raise ValueError('previous failed batch requires review')
            if not (local/'local_result_index.json').exists():materialize_results(archive,local)
            t.put_bytes(root+'/acks/'+ident+'.json',json.dumps(ack).encode());completed.append(ident);continue
        staged=a.output/'inputs'/(ident+'.zip');sha=build_input(batch,rows,staged)
        t.put_file(root+'/inbox/'+ident+'.zip',staged)
        t.put_bytes(root+'/inbox/'+ident+'.ready.json',json.dumps({'sha256':sha,'bytes':staged.stat().st_size}).encode())
        print(json.dumps({'batch_uploaded':ident,'papers':len(batch['source_sha256']),'completed_batches':len(completed)}),flush=True)
        while True:
            ready=t.get_json(root+'/outbox/'+ident+'.ready.json')
            if ready:break
            status=t.get_json(root+'/status.json')
            missing_since=observe_runtime_status(status,missing_since,time.monotonic())
            signature=(status or {}).get('status'),(status or {}).get('batch')
            save(a.output/'transport_status.json',{'remote':status,'completed_batches':len(completed),'current_batch':ident,'last_seen_utc':datetime.now(timezone.utc).isoformat()})
            if signature!=last_status:print(json.dumps({'remote_status':signature}),flush=True);last_status=signature
            if status and status['status']=='session_time_bound':print('RUNTIME_SESSION_BOUND_REQUIRES_RESUME',flush=True);return
            if status and status['status']=='worker_failed':raise RuntimeError('remote worker failed; retained files require inspection')
            time.sleep(10)
        t.download(root+'/outbox/'+ident+'.zip',archive);ack=verify_archive(archive,ready,batch);materialize_results(archive,local);save(verified,ack);save(local/'remote_receipt.json',ready)
        t.put_bytes(root+'/acks/'+ident+'.json',json.dumps(ack).encode())
        if ack['status']!='complete':raise RuntimeError('failed batch archived; review before retry')
        completed.append(ident);staged.unlink()
        new_count+=1
        print(json.dumps({'batch_archived':ident,'papers':len(batch['source_sha256']),'completed_batches':len(completed),'sha256':ack['archive_sha256']}),flush=True)
        if a.max_new_batches and new_count>=a.max_new_batches:
            print('BOUNDED_TRANSPORT_COMPLETE',new_count,flush=True);return
    save(a.output/'all_batches_verified.json',{'batches':len(completed),'papers':plan['pending'],'all_archives_verified':True,'source_accuracy_verified':False,'analysis_ready':False})
    print('ALL_BATCH_ARCHIVES_VERIFIED',len(completed),flush=True)


if __name__=='__main__':main()
