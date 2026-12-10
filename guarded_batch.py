"""Drop-in alternative entry point for the snapshotted parallel_batch.py.

Frozen OCR Python files are never edited. Recovery reruns a shard using verified
raw caches; only calls without committed outputs execute the model again.
"""
from pathlib import Path
import importlib.util, json, os, signal, shutil, subprocess, sys, time, uuid, zipfile
from guard_core import Policy, StallTracker, CheckpointStore, expected_regions, atomic_json, sha, read

REAL=subprocess


def worker_script(args):
    if '--script' in args:
        i=args.index('--script')
        if i+1<len(args) and Path(args[i+1]).name=='run_local.py':return Path(args[i+1])
    if args and Path(args[-1]).name=='run_local.py':return Path(args[-1])
    return None


def gate_paths(args,work):
    if '--ready' not in args or '--go' not in args:return None
    ready=Path(args[args.index('--ready')+1]).resolve();go=Path(args[args.index('--go')+1]).resolve()
    if ready.parent!=work or not go.is_relative_to(work.parent):raise ValueError('unsafe initialization gate path')
    return ready,go


class GPUSampler:
    def __init__(self):self.time=-100.;self.value=None
    def __call__(self):
        now=time.monotonic()
        if now-self.time>=5:
            self.time=now
            try:self.value=float(REAL.check_output(['nvidia-smi','--query-gpu=utilization.gpu','--format=csv,noheader,nounits'],text=True,timeout=4).strip())
            except (OSError,ValueError,REAL.SubprocessError):self.value=None
        return self.value


class ManagedWorker:
    def __init__(self,args,*,env,checkpoint_root,policy=Policy(),gpu=None,**kwargs):
        self.args=args;self.env=dict(env);self.kwargs=kwargs;self.policy=policy;self.gpu=gpu or GPUSampler()
        self.work=Path(env['OCR_WORKDIR']).resolve();self.store=CheckpointStore(checkpoint_root)
        self.gate=gate_paths(args,self.work)
        self.expected=expected_regions(self.work,self.env);self.control=self.work/'recovery_guard';self.control.mkdir(exist_ok=True)
        self.ledger=self.control/'retry_ledger.json';self.retries=read(self.ledger)['retries'] if self.ledger.exists() else 0
        self.closed=False;self.retry_log=None;self.last_check=-100.;self.reason=None
        self.store.restore(self.work,self.expected)
        self._start(initial=True)
    @property
    def pid(self):return self.proc.pid
    @property
    def returncode(self):return self.proc.returncode
    def event(self,kind,**details):
        # Unique events avoid contention on the live transport status file.
        atomic_json(self.control/(str(time.time_ns())+'_'+uuid.uuid4().hex+'.json'),
                    {'event':kind,'unix':time.time(),'pid':self.proc.pid,'retries':self.retries,**details})
    def _start(self,initial=False):
        kw=dict(self.kwargs)
        if os.name=='posix':kw['start_new_session']=True
        if not initial:
            self.retry_log=(self.control/f'retry_{self.retries}.log').open('wb');kw['stdout']=self.retry_log;kw['stderr']=REAL.STDOUT
            # The prior marker is preserved with its attempt; it must not certify a new constructor.
            if self.gate:self.gate[0].unlink(missing_ok=True)
        self.proc=REAL.Popen(self.args,env=self.env,**kw)
        self.tracker=StallTracker(self.policy,time.monotonic())
        self.tracker.count=len(self.store.harvest(self.work,self.expected))
        self.event('worker_started',reused_raw_tables=self.tracker.count,expected_tables=len(self.expected))
    def _stop_owned(self,force=False):
        if self.proc.poll() is not None:return
        try:
            if os.name=='posix' and os.getpgid(self.proc.pid)==self.proc.pid:
                os.killpg(self.proc.pid,signal.SIGKILL if force else signal.SIGTERM)
            elif force:self.proc.kill()
            else:self.proc.terminate()
        except ProcessLookupError:return
        try:self.proc.wait(timeout=8)
        except REAL.TimeoutExpired:
            if force:raise RuntimeError('owned worker did not exit after bounded TERM/KILL; preserve runtime')
            self._stop_owned(force=True)
    def _retry(self,reason):
        self._stop_owned()
        if self.retry_log is not None:self.retry_log.close();self.retry_log=None
        completed=self.store.harvest(self.work,self.expected)
        # Never remove a failed attempt. A sibling snapshot does not recurse into itself.
        dest=self.work.parent/'guard_preserved_attempts'/self.work.name/('attempt_'+str(self.retries)+'_'+uuid.uuid4().hex[:10])
        shutil.copytree(self.work,dest)
        self.event('attempt_preserved',reason=reason,completed_raw_tables=len(completed),snapshot=str(dest))
        if self.retries>=self.policy.max_retries:
            self.closed=True;self.reason='retry_budget_exhausted'
            atomic_json(self.control/'attention.json',{'reason':self.reason,'trigger':reason,
                'completed_raw_tables':len(completed),'checkpoint_root':str(self.store.root),
                'next_action':'pause dispatch; mirror partial results and request MCP release after verification'})
            return False
        self.retries+=1;atomic_json(self.ledger,{'retries':self.retries,'max_retries':self.policy.max_retries})
        self.store.restore(self.work,self.expected)
        self._start();return True
    def _recoverable_exit(self):
        log=self.control/f'retry_{self.retries}.log' if self.retries else self.work/'console.log'
        text=log.read_text(errors='replace')[-20000:].lower() if log.exists() else ''
        return any(x in text for x in ['out of memory','cublas_status_alloc_failed','cuda error','cuda_error','culibrarygetmodule'])
    def poll(self):
        rc=self.proc.poll()
        if self.closed:return rc
        now=time.monotonic()
        if rc is not None:
            self.store.harvest(self.work,self.expected)
            if rc!=0 and self._recoverable_exit() and self._retry('recoverable_gpu_exit'):return None
            self.closed=True
            if self.retry_log is not None:self.retry_log.close();self.retry_log=None
            return rc
        if now-self.last_check>=min(2.,self.policy.no_progress_seconds/4):
            self.last_check=now;count=len(self.store.harvest(self.work,self.expected))
            if self.gate and self.gate[0].exists() and not self.gate[1].exists():
                marker=read(self.gate[0])
                if marker.get('pid')!=self.pid:raise ValueError('model readiness belongs to a different process')
                # Waiting for the parent to finish loading another model is intentional.
                self.tracker.last_progress=now;self.tracker.idle_since=None
                return None
            # Fully restored shards run CPU postprocessing and never occupy the GPU.
            # They retain the hard deadline, but GPU idleness is not a stall signal.
            reason=self.tracker.observe(now,count,100 if count==len(self.expected) else self.gpu())
            if reason:
                if self._retry(reason):return None
                return self.proc.returncode
        return None
    def terminate(self):self.closed=True;self._stop_owned()
    def kill(self):self.closed=True;self._stop_owned(force=True)
    def wait(self,timeout=None):
        # Called by the baseline only during final cleanup. Never restart here.
        self.closed=True
        try:return self.proc.wait(timeout=timeout)
        finally:
            if self.retry_log is not None:self.retry_log.close();self.retry_log=None


class SubprocessProxy:
    """Patch only this imported baseline module, never the global subprocess module."""
    def __init__(self,store,policy):self.store=store;self.policy=policy;self.gpu=GPUSampler();self.workers=[]
    def __getattr__(self,name):return getattr(REAL,name)
    def Popen(self,args,**kw):
        if worker_script(args) is not None and 'OCR_WORKDIR' in kw.get('env',{}):
            if worker_script(args).resolve()!=Path(kw['env']['OCR_WORKDIR']).resolve()/'input/run_local.py':
                raise ValueError('guarded worker script differs from owned frozen input')
            worker=ManagedWorker(args,checkpoint_root=self.store,policy=self.policy,gpu=self.gpu,**kw)
            self.workers.append(worker);return worker
        return REAL.Popen(args,**kw)
    def run(self,args,**kw):
        # Frozen baseline uses run(), rather than Popen(), for zero/one-table
        # batches. Apply the same guard without editing that scientific runner.
        if worker_script(args) is None:return REAL.run(args,**kw)
        check=kw.pop('check',False);env=kw.pop('env',None) or dict(os.environ)
        worker=self.Popen(args,env=env,**kw)
        try:
            while worker.poll() is None:time.sleep(.05)
            result=REAL.CompletedProcess(args,worker.returncode)
            if check and result.returncode:raise REAL.CalledProcessError(result.returncode,args)
            return result
        finally:
            worker.terminate();worker.wait(timeout=10)


def main():
    here=Path(__file__).resolve().parent
    identity=json.loads(os.environ.get('OCR_RECOVERY_EXECUTION_IDENTITY','{}'))
    if not identity.get('model_archive_sha256') or not identity.get('package_versions'):
        raise ValueError('Verified model/package identity is required for production checkpoint reuse')
    for name,h in read(here/'BASELINE_SHA256.json').items():
        if sha(here/'baseline'/name)!=h:raise ValueError('snapshotted controller changed; revalidate before deployment')
    for name,h in read(here/'ADAPTED_SHA256.json').items():
        if sha(here/name)!=h:raise ValueError('adapted capacity controller changed; revalidate before deployment')
    spec=importlib.util.spec_from_file_location('guard_capacity_parallel_batch',here/'adapted_parallel_batch.py')
    batch=importlib.util.module_from_spec(spec);spec.loader.exec_module(batch)
    root=Path(os.environ['OCR_CHECKPOINT_ROOT']);policy=Policy()
    os.environ['OCR_INIT_READY_TIMEOUT_SECONDS']=str(policy.hard_no_progress_seconds*(policy.max_retries+1)+60)
    proxy=SubprocessProxy(root,policy);batch.subprocess=proxy
    original_package=batch.package
    def package_with_recovery_receipt(work,summary,samples,start):
        meta=Path(work)/'results/orchestration_recovery_guard';meta.mkdir(exist_ok=True)
        successful_latency=0.;reports=[]
        for i,w in enumerate(proxy.workers):
            shutil.copytree(w.control,meta/f'worker_{i}',dirs_exist_ok=False)
            preserved=w.work.parent/'guard_preserved_attempts'/w.work.name
            for attempt in sorted(preserved.glob('attempt_*')):
                if not attempt.is_dir():continue
                archive=meta/f'worker_{i}_{attempt.name}.zip';inventory={}
                with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
                    for p in sorted(attempt.rglob('*')):
                        if p.is_file():
                            name=p.relative_to(attempt).as_posix();inventory[name]=sha(p);z.write(p,name)
                    z.writestr('PRESERVED_ATTEMPT_SHA256SUMS.json',json.dumps(inventory,sort_keys=True))
            for (paper,region),e in w.expected.items():
                call=w.work/'results'/paper/region/'baseline/call.json'
                if call.exists():successful_latency+=read(call).get('predict_seconds',0)
            reports.append({'worker':i,'retries':w.retries,'final_returncode':w.returncode,'reason':w.reason})
        if proxy.workers:
            summary['predict_seconds']=successful_latency
            summary['prediction_time_semantics']='sum of successful original per-call latencies, including preserved attempts; parallel calls overlap'
        summary.update(orchestration_version='mcp-recovery-guard-v2-capacity-v5',automatic_gpu_retry_budget=policy.max_retries*len(proxy.workers),
            recovery_guard={'per_worker_retry_limit':policy.max_retries,'workers':reports,
                'failed_inflight_compute_unmeasured':any(w.retries for w in proxy.workers),
                'source_accuracy_verified':False})
        ops=Path(work)/'results/execution_orchestration';ops.mkdir(exist_ok=True)
        shutil.copytree(here/'baseline',ops/'baseline',ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(here/'BASELINE_SHA256.json',ops/'BASELINE_SHA256.json')
        shutil.copyfile(here/'ADAPTED_SHA256.json',ops/'ADAPTED_SHA256.json')
        return original_package(work,summary,samples,start)
    batch.package=package_with_recovery_receipt
    def terminate_owned(signum,frame):
        # Managed children have their own POSIX sessions. They must not survive
        # termination of this controller and continue consuming the GPU.
        for w in proxy.workers:w.terminate()
        raise SystemExit(128+signum)
    old_handler=signal.signal(signal.SIGTERM,terminate_owned)
    try:return batch.main()
    finally:
        for w in proxy.workers:w.terminate()
        signal.signal(signal.SIGTERM,old_handler)


if __name__=='__main__':sys.exit(main())
