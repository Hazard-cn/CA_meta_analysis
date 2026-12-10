"""Conservative recovery primitives. Never infer scientific correctness from cache reuse."""
from pathlib import Path, PurePosixPath
from dataclasses import dataclass
import hashlib, json, os, time, uuid, zipfile


def read(p):
    return json.loads(Path(p).read_text(encoding='utf-8'))


def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(4*1024**2),b''):h.update(b)
    return h.hexdigest()


def atomic_json(path,data,attempts=12,sleep=time.sleep):
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True)
    temp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    for i in range(attempts):
        try:temp.replace(p);return
        except PermissionError:
            if i==attempts-1:raise
            sleep(min(.02*2**i,.25))


def fingerprint(inp,model_root,max_pixels,max_tokens):
    first=hashlib.sha256(json.dumps({p.name:sha(p) for p in sorted(Path(inp).glob('*.py'))},sort_keys=True).encode()).hexdigest()
    return hashlib.sha256((first+str(max_pixels)+str(max_tokens)+str(model_root)).encode()).hexdigest()


@dataclass(frozen=True)
class Policy:
    no_progress_seconds:float=600
    idle_seconds:float=120
    hard_no_progress_seconds:float=1800
    idle_gpu_percent:float=3
    max_retries:int=1


class StallTracker:
    """Only committed model outputs count as progress; logs and heartbeats do not."""
    def __init__(self,policy,now):
        self.policy=policy;self.last_progress=now;self.count=0;self.idle_since=None
    def observe(self,now,count,gpu_util):
        if count!=self.count:
            if count<self.count:raise ValueError('committed checkpoint count decreased')
            self.count=count;self.last_progress=now;self.idle_since=None
        if gpu_util is None or gpu_util>self.policy.idle_gpu_percent:self.idle_since=None
        elif self.idle_since is None:self.idle_since=now
        age=now-self.last_progress
        if age>=self.policy.hard_no_progress_seconds:return 'hard_no_progress_timeout'
        if age>=self.policy.no_progress_seconds and self.idle_since is not None and now-self.idle_since>=self.policy.idle_seconds:
            return 'no_progress_and_gpu_idle'
        return None


def expected_regions(work,env):
    work=Path(work);inp=work/'input';manifest=read(inp/'sample_manifest.json')
    fp=fingerprint(inp,Path(env['OCR_MODEL_ROOT']),int(env.get('OCR_MAX_PIXELS','786432')),int(env.get('OCR_MAX_TOKENS','4096')))
    result={}
    for paper in manifest['selected']:
        if sha(inp/paper['pdf'])!=paper['sha256']:raise ValueError('source PDF hash mismatch')
        targets=read(work/'results'/paper['code']/'targets.json')
        if targets['source_sha256']!=paper['sha256']:raise ValueError('target source mismatch')
        for t in targets['targets']:
            # Cross-shard image paths refer to the already verified parent scan.
            image=Path(t['crop_file']);key=(paper['code'],t['id'])
            if key in result:raise ValueError('duplicate table target')
            for name in key:
                if Path(name).name!=name or name in ('.','..'):raise ValueError('unsafe region name')
            result[key]={'source_sha256':paper['sha256'],'input_sha256':sha(image),'code_fingerprint':fp,
                'pdf_page':t['pdf_page'],'source_bbox_points':t['source_bbox_points'],
                'paper':paper['code'],'region':t['id'],
                'execution_identity':json.loads(env.get('OCR_RECOVERY_EXECUTION_IDENTITY','{}'))}
    return result


def cache_key(expected):
    return hashlib.sha256(json.dumps(expected,sort_keys=True,separators=(',',':')).encode()).hexdigest()


class CheckpointStore:
    """Immutable per-table ZIPs, published only after call/raw/source identity validation."""
    def __init__(self,root):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
    def publish(self,region,expected):
        region=Path(region);base=region/'baseline';call_path=base/'call.json'
        if not call_path.exists():return None
        try:call=read(call_path)
        except (FileNotFoundError,json.JSONDecodeError):return None
        raw=base/'raw_table.html'
        if not raw.exists():return None
        if call.get('input_sha256')!=expected['input_sha256'] or call.get('code_fingerprint')!=expected['code_fingerprint']:
            raise ValueError('completed call does not match source crop/code')
        if call.get('output_sha256')!=sha(raw):raise ValueError('completed raw output hash mismatch')
        payload={'baseline/call.json':call_path,'baseline/raw_table.html':raw}
        rj=base/'raw_result.json'
        if rj.exists():
            try:data=read(rj)
            except json.JSONDecodeError:return None
            if 'parsing_res_list' in data and '\n'.join(b['block_content'] for b in data['parsing_res_list'])!=raw.read_text(encoding='utf-8'):
                raise ValueError('raw JSON and raw HTML differ')
            payload['baseline/raw_result.json']=rj
        sums={n:sha(p) for n,p in payload.items()};ident=cache_key(expected);dest=self.root/(ident+'.zip')
        manifest={'schema':1,'identity':expected,'files':sums,'scientific_accuracy_verified':False}
        if dest.exists():
            prior=verify_checkpoint(dest,expected)
            if prior['files']!=sums:raise ValueError('conflicting checkpoint; preserve both attempts for review')
            return dest
        temp=dest.with_name(dest.name+'.'+uuid.uuid4().hex+'.tmp')
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
            for n,p in payload.items():z.write(p,n)
            z.writestr('checkpoint_manifest.json',json.dumps(manifest,sort_keys=True))
        verify_checkpoint(temp,expected)
        # A worker owns each key. If an unexpected competitor appeared, fail closed.
        if dest.exists():raise ValueError('checkpoint publication collision')
        temp.replace(dest)
        return dest
    def harvest(self,work,expected):
        found=[]
        for (paper,region),e in expected.items():
            p=self.publish(Path(work)/'results'/paper/region,e)
            if p:found.append(p)
        return found
    def restore(self,work,expected):
        restored=0
        for (paper,region),e in expected.items():
            p=self.root/(cache_key(e)+'.zip')
            if not p.exists():continue
            manifest=verify_checkpoint(p,e);dest=Path(work)/'results'/paper/region
            with zipfile.ZipFile(p) as z:
                for n,h in manifest['files'].items():
                    target=dest/n
                    if target.exists():
                        if sha(target)!=h:raise ValueError('existing output differs; refuse overwrite')
                        continue
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with target.open('xb') as f:f.write(z.read(n))
            restored+=1
        return restored


def verify_checkpoint(path,expected=None):
    with zipfile.ZipFile(path) as z:
        if z.testzip():raise ValueError('checkpoint CRC mismatch')
        names=z.namelist()
        if len(names)!=len(set(names)):raise ValueError('duplicate ZIP member')
        for n in names:
            p=PurePosixPath(n)
            if p.is_absolute() or '..' in p.parts or ':' in n or '\\' in n:raise ValueError('unsafe ZIP member')
        m=json.loads(z.read('checkpoint_manifest.json'))
        if expected is not None and m['identity']!=expected:raise ValueError('checkpoint identity mismatch')
        if set(names)!=set(m['files'])|{'checkpoint_manifest.json'}:raise ValueError('checkpoint inventory mismatch')
        required={'baseline/call.json','baseline/raw_table.html'}
        if not required.issubset(m['files']):raise ValueError('missing raw evidence')
        if set(m['files'])-required-{'baseline/raw_result.json'}:raise ValueError('unexpected checkpoint payload')
        for n,h in m['files'].items():
            if hashlib.sha256(z.read(n)).hexdigest()!=h:raise ValueError('checkpoint member hash mismatch')
        c=json.loads(z.read('baseline/call.json'));e=m['identity']
        if c['input_sha256']!=e['input_sha256'] or c['code_fingerprint']!=e['code_fingerprint'] or c['output_sha256']!=m['files']['baseline/raw_table.html']:
            raise ValueError('checkpoint call provenance mismatch')
    return m


def release_certificate(snapshot,local_inventory,runtime,now):
    """No boolean-only ACK: reread actual local bytes before permitting MCP release."""
    if snapshot.get('runtime')!=runtime or not snapshot.get('owned_by_task'):raise ValueError('runtime ownership mismatch')
    if not snapshot.get('dispatch_paused') or snapshot.get('active_workers')!=0:raise ValueError('runtime is not quiescent')
    if not snapshot.get('complete_inventory') or not snapshot.get('nonce'):raise ValueError('incomplete remote inventory')
    if not 0<=now-snapshot['captured_unix']<=120:raise ValueError('stale remote snapshot')
    items=snapshot['artifacts'];seen=set()
    for item in items:
        ident=item['id']
        if ident in seen:raise ValueError('duplicate remote artifact')
        seen.add(ident);local=local_inventory.get(ident)
        if not local or sha(local['path'])!=item['sha256']:raise ValueError('an output is not verified locally')
    return {'runtime':runtime,'nonce':snapshot['nonce'],'snapshot_sha256':hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest(),
        'artifacts_verified':len(items),'release_allowed':True,'issued_unix':now,'credentials_archived':False}
