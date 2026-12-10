"""Mirror table checkpoints without interrupting the main archive bridge.

Uses the existing short-lived MCP connection file, never stores or prints it.
No runtime is deleted by this program.
"""
from pathlib import Path
import argparse,sys,time,json,requests
sys.path.insert(0,str(Path(__file__).resolve().parent/'baseline'))
from prefetch_bridge import RefreshSafeTransport
from guard_core import verify_checkpoint,atomic_json,sha,cache_key


class CheckpointTransport(RefreshSafeTransport):
    def request(self,*args,**kwargs):
        kwargs.setdefault('transport_attempts',2)
        kwargs.setdefault('transport_timeout',(15,45))
        return super().request(*args,**kwargs)


def mirror_once(t,remote,local):
    local=Path(local);local.mkdir(parents=True,exist_ok=True)
    r=t.request('GET','api/contents/'+t.path(remote),params={'content':1},transport_attempts=2,transport_timeout=(15,30))
    # Expired Colab proxy credentials also return 404. Never renew the client
    # lease on this response or silently treat existing cloud results as absent.
    if r is None:raise RuntimeError('checkpoint endpoint unavailable; refresh MCP connection and verify directory')
    data=r.json()
    if data.get('type')!='directory':raise ValueError('checkpoint endpoint is not a directory')
    new=0;seen=[]
    for entry in data['content']:
        name=entry['name']
        if entry.get('type')!='file' or not name.endswith('.zip'):continue
        if len(name)!=68 or any(c not in '0123456789abcdef' for c in name[:-4]):raise ValueError('unexpected checkpoint filename')
        p=local/name
        if not p.exists():
            temp=local/(name+'.download');t.download(remote+'/'+name,temp)
            m=verify_checkpoint(temp)
            if cache_key(m['identity'])+'.zip'!=name:raise ValueError('checkpoint filename identity mismatch')
            temp.replace(p);new+=1
        else:
            m=verify_checkpoint(p)
            if cache_key(m['identity'])+'.zip'!=name:raise ValueError('checkpoint filename identity mismatch')
        seen.append({'id':name[:-4],'path':str(p.resolve()),'sha256':sha(p)})
    atomic_json(local/'mirror_inventory.json',{'verified_unix':time.time(),'artifacts':seen,'credentials_archived':False})
    return {'new':new,'verified':len(seen),'remote_directory_missing':False}


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--connection',required=True);ap.add_argument('--remote-root',required=True)
    ap.add_argument('--output',type=Path,required=True);ap.add_argument('--once',action='store_true');args=ap.parse_args()
    t=CheckpointTransport(args.connection);failures=0
    while True:
        try:
            result=mirror_once(t,args.remote_root+'/checkpoints',args.output);failures=0
            # Lease is independent of noisy UI status. The main MCP supervisor watches it.
            t.put_bytes(args.remote_root+'/checkpoint_client_lease.json',json.dumps({'unix':time.time(),'verified':result['verified']}).encode())
            print(json.dumps(result),flush=True)
            if args.once:return
        except (OSError,RuntimeError,json.JSONDecodeError,requests.RequestException) as exc:
            failures+=1
            atomic_json(args.output/'connection_attention.json',{'unix':time.time(),'failures':failures,
                'kind':type(exc).__name__,'action':'request MCP reconnection; pause new batches if client lease is stale'})
            if failures>=3:raise RuntimeError('checkpoint connection unavailable; preserved files require MCP supervisor') from None
        time.sleep(20)


if __name__=='__main__':main()
