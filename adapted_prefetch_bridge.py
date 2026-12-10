"""One-batch input prefetch plus verified archive download for the MCP dispatcher."""
from pathlib import Path,PurePosixPath
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent/"baseline"))
from concurrent.futures import ThreadPoolExecutor
import argparse,json,zipfile,hashlib,time
from datetime import datetime,timezone
from mcp_file_bridge import Transport,read,save,digest,build_input,verify_archive,materialize_results,observe_runtime_status


class RefreshSafeTransport(Transport):
    def request(self,*args,**kwargs):
        # An unavailable status endpoint must not spend half an hour in retries.
        method=args[0] if args else kwargs.get('method')
        kwargs.setdefault('transport_attempts',3)
        kwargs.setdefault('transport_timeout',(15,45) if method=='GET' and not kwargs.get('stream') else (20,60))
        for attempt in range(10):
            try:return super().request(*args,**kwargs)
            except (json.JSONDecodeError,PermissionError):
                # The temporary credential file may be replaced during MCP refresh.
                if attempt==9:raise RuntimeError('temporary connection refresh did not settle') from None
                time.sleep(.05)


def validate_staged_input(path,batch):
    with zipfile.ZipFile(path) as z:
        if z.testzip():raise ValueError('staged ZIP CRC mismatch')
        for n in z.namelist():
            p=PurePosixPath(n)
            if p.is_absolute() or '..' in p.parts or '\\' in n or ':' in n:raise ValueError('unsafe staged member path')
        sums=json.loads(z.read('SHA256SUMS.json'));manifest=json.loads(z.read('sample_manifest.json'))
        if set(z.namelist())!=set(sums)|{'SHA256SUMS.json'}:raise ValueError('staged member inventory mismatch')
        if [p['sha256'] for p in manifest['selected']]!=batch['source_sha256']:raise ValueError('staged paper identity mismatch')
        for n,h in sums.items():
            if hashlib.sha256(z.read(n)).hexdigest()!=h:raise ValueError('staged member hash mismatch')
        for p in manifest['selected']:
            if sums.get(p['pdf'])!=p['sha256']:raise ValueError('staged PDF identity mismatch')
    return digest(path)


def stage_batch(connection,root,batch,rows,output,transport_factory=RefreshSafeTransport):
    # Each staging thread owns its HTTP session. It never touches current output files.
    t=transport_factory(connection);staged=Path(output)/'inputs'/(batch['id']+'.zip')
    if staged.exists():sha=validate_staged_input(staged,batch)
    else:sha=build_input(batch,rows,staged)
    meta={'sha256':sha,'bytes':staged.stat().st_size};remote=root+'/inbox/'+batch['id']
    prior=t.get_json(remote+'.ready.json')
    if prior is not None:
        if prior.get('sha256')!=sha or prior.get('bytes')!=meta['bytes']:
            raise ValueError('existing runtime input differs; preserve both for review')
        action='reused_identical_ready_input'
    else:
        t.put_file(remote+'.zip',staged);t.put_bytes(remote+'.ready.json',json.dumps(meta).encode());action='uploaded'
    save(Path(output)/'inputs'/(batch['id']+'.transport.json'),{'batch':batch['id'],**meta,'action':action,'utc':datetime.now(timezone.utc).isoformat()})
    print(json.dumps({'input_ready':batch['id'],'papers':len(batch['source_sha256']),'action':action}),flush=True)
    return meta


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--connection',required=True);ap.add_argument('--bundle-root',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True);ap.add_argument('--remote-root',default='content/ocr_v190_mcp')
    ap.add_argument('--max-new-batches',type=int,default=0);a=ap.parse_args();root=a.remote_root;t=RefreshSafeTransport(a.connection)
    plan=read(a.bundle_root/'code/mcp_plan.json');rows={r['sha256']:r for r in read(a.bundle_root/'local_transport_manifest.json')['papers']}
    remote_plan=t.get_json(root+'/code/mcp_plan.json')
    if remote_plan is None:raise RuntimeError('runtime plan endpoint unavailable; refresh MCP connection')
    if remote_plan!=plan:raise ValueError('runtime plan differs from frozen local plan')
    for n in ['inputs','batches']:(a.output/n).mkdir(parents=True,exist_ok=True)
    completed=[];todo=[];remote=t.get_json(root+'/status.json') or {};known=remote.get('archive_sha256_by_batch',{})
    for b in plan['batches']:
        folder=a.output/'batches'/b['id'];v=folder/'verified.json'
        if not v.exists():todo.append(b);continue
        ack=read(v)
        if ack.get('batch')!=b['id'] or ack.get('status')!='complete' or not ack.get('local_archive_verified') or ack['source_sha256']!=b['source_sha256'] or digest(folder/'results.zip')!=ack['archive_sha256']:
            raise ValueError('local archive cannot be reused')
        if not (folder/'local_result_index.json').exists():materialize_results(folder/'results.zip',folder)
        if known.get(b['id'])!=ack['archive_sha256']:t.put_bytes(root+'/acks/'+b['id']+'.json',json.dumps(ack).encode())
        completed.append(b['id'])
    if a.max_new_batches:todo=todo[:a.max_new_batches]
    print(json.dumps({'completed_batches_reused':len(completed),'selected_new_batches':len(todo),'prefetch_depth':1}),flush=True)
    missing_since=None;last_status=None;new_count=0
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix='one_batch_prefetch') as pool:
        future=pool.submit(stage_batch,a.connection,root,todo[0],rows,a.output) if todo else None
        for i,b in enumerate(todo):
            future.result();ident=b['id'];folder=a.output/'batches'/ident;folder.mkdir(exist_ok=True)
            future=pool.submit(stage_batch,a.connection,root,todo[i+1],rows,a.output) if i+1<len(todo) else None
            while True:
                ready=t.get_json(root+'/outbox/'+ident+'.ready.json')
                if ready:break
                status=t.get_json(root+'/status.json');missing_since=observe_runtime_status(status,missing_since,time.monotonic())
                save(a.output/'transport_status.json',{'remote':status,'completed_batches':len(completed),'current_batch':ident,
                    'prefetch_depth':1,'mode':'prefetch_and_async_archive','last_seen_utc':datetime.now(timezone.utc).isoformat()})
                signature=(status or {}).get('status'),(status or {}).get('batch')
                if signature!=last_status:print(json.dumps({'remote_status':signature}),flush=True);last_status=signature
                if status and status['status'] in ['session_time_bound','boundary_paused']:
                    print('RUNTIME_AT_SAFE_BOUNDARY',flush=True);return
                if status and status['status']=='worker_failed':raise RuntimeError('remote worker failed; outputs retained for review')
                time.sleep(3)
            archive=folder/'results.zip'
            if archive.exists():verify_archive(archive,ready,b)
            else:t.download(root+'/outbox/'+ident+'.zip',archive)
            ack=verify_archive(archive,ready,b);materialize_results(archive,folder);save(folder/'verified.json',ack);save(folder/'remote_receipt.json',ready)
            t.put_bytes(root+'/acks/'+ident+'.json',json.dumps(ack).encode())
            if ack['status']!='complete':raise RuntimeError('failed batch archived; no automatic retry')
            completed.append(ident);new_count+=1;(a.output/'inputs'/(ident+'.zip')).unlink(missing_ok=True)
            print(json.dumps({'batch_archived':ident,'papers':len(b['source_sha256']),'completed_batches':len(completed),'sha256':ack['archive_sha256']}),flush=True)
    if len(completed)==len(plan['batches']):
        save(a.output/'all_batches_verified.json',{'batches':len(completed),'papers':plan['pending'],'all_archives_verified':True,'source_accuracy_verified':False,'analysis_ready':False})
        print('ALL_BATCH_ARCHIVES_VERIFIED',len(completed),flush=True)
    else:print('BOUNDED_TRANSPORT_COMPLETE',new_count,flush=True)


if __name__=='__main__':main()
