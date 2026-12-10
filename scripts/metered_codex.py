"""Run Codex with an append-only event journal and measured end-to-end throughput.

No timeout or token cap; no automatic hidden retries. Every attempt has a new
directory. Cached inputs are a subset of inputs; reasoning is a subset of output.
"""
from __future__ import annotations
import argparse,json,os,queue,shutil,subprocess,threading,time
from pathlib import Path
from datetime import datetime,timezone
from prepare_pdf import sha256

def utc():return datetime.now(timezone.utc).isoformat()

def usage_total(usages):
    keys=('input_tokens','cached_input_tokens','cache_write_input_tokens','output_tokens','reasoning_output_tokens')
    out={k:sum(u[k] for u in usages) if usages and all(isinstance(u.get(k),int) and u[k]>=0 for u in usages) else None for k in keys}
    if out['input_tokens'] is not None and out['cached_input_tokens'] is not None and out['cached_input_tokens']>out['input_tokens']:
        raise ValueError('Cached input exceeds total input')
    if out['reasoning_output_tokens'] is not None and out['output_tokens'] is not None and out['reasoning_output_tokens']>out['output_tokens']:
        raise ValueError('Reasoning exceeds total output')
    out['total_throughput_tokens']=out['input_tokens']+out['output_tokens'] if out['input_tokens'] is not None and out['output_tokens'] is not None else None
    out['uncached_input_tokens']=out['input_tokens']-out['cached_input_tokens'] if out['input_tokens'] is not None and out['cached_input_tokens'] is not None else None
    out['noncached_input_plus_output_tokens']=out['uncached_input_tokens']+out['output_tokens'] if out['uncached_input_tokens'] is not None and out['output_tokens'] is not None else None
    return out

def run(workdir,prompt,output,model='gpt-6.1-terra',reasoning='xhigh',tier='default',codex='codex',stage='extraction',attempt_reason='initial_run',timeout_seconds=None):
    workdir=Path(workdir).resolve(strict=True);prompt=Path(prompt).resolve(strict=True);output=Path(output).resolve()
    if output.exists():raise FileExistsError('Use a new attempt directory; previous costs must be retained')
    executable=shutil.which(codex)
    if not executable:raise ValueError('Installed Codex executable not found')
    output.mkdir(parents=True)
    command=[executable,'-a','never','-c',f'model_reasoning_effort="{reasoning}"','-c',f'service_tier="{tier}"',
             'exec','-C',str(workdir),'-s','workspace-write','--skip-git-repo-check','--ephemeral','--json','--color','never',
             '-m',model,'-o',str(output/'last_message.txt'),'-']
    version=subprocess.run([executable,'--version'],capture_output=True,text=True,check=True).stdout.strip()
    start=time.monotonic();started=utc()
    meta={'started_at_utc':started,'stage':stage,'attempt_reason':attempt_reason,
          'workdir':str(workdir),'prompt':str(prompt),'prompt_sha256':sha256(prompt),'command':command,
          'cli_version':version,'model_requested':model,'reasoning_effort_requested':reasoning,'service_tier_requested':tier,
          'timeout_seconds':timeout_seconds,'token_limit':None,'usage_source':'Codex exec JSON turn.completed events',
          'usage_semantics':'input includes cached input; output includes reasoning; throughput=input+output',
          'stage_attribution':'Whole CLI invocation; no fabricated internal function or HTTP-request allocation',
          'scope':'Subprocess only; parent development/review conversation tracked separately',
          'rate_scope':'Wall-clock average including tool time and startup; not pure model generation speed'}
    (output/'invocation.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
    q=queue.Queue();usages=[];events=[];errors=[];items={};thread_id=None;first_event=None
    process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd=workdir)
    def pump(stream,name):
        for line in iter(stream.readline,b''):q.put((name,line,time.monotonic(),utc()))
        q.put((name,None,time.monotonic(),utc()))
    for stream,name in ((process.stdout,'stdout'),(process.stderr,'stderr')):
        threading.Thread(target=pump,args=(stream,name),daemon=True).start()
    process.stdin.write(prompt.read_bytes());process.stdin.close()
    closed=set();last_heartbeat=start;timed_out=False
    with (output/'codex_events.jsonl').open('xb') as raw,(output/'codex_stderr.log').open('xb') as err,(output/'timestamped_events.jsonl').open('x',encoding='utf-8') as journal:
        while len(closed)<2:
            try:name,line,stamp,when=q.get(timeout=1)
            except queue.Empty:
                if timeout_seconds and not timed_out and time.monotonic()-start>=timeout_seconds:
                    timed_out=True;errors.append({'type':'timeout','after_seconds':time.monotonic()-start});process.kill()
                if time.monotonic()-last_heartbeat>=30:
                    (output/'live_status.json').write_text(json.dumps({'pid':process.pid,'elapsed_seconds':time.monotonic()-start,'event_count':len(events),'last_event':events[-1] if events else None,'completed_turns':len(usages),'usage_so_far':usage_total(usages),'status':'running'},ensure_ascii=False,indent=2),encoding='utf-8');last_heartbeat=time.monotonic()
                continue
            if line is None:closed.add(name);continue
            (raw if name=='stdout' else err).write(line);(raw if name=='stdout' else err).flush()
            if name!='stdout':continue
            try:event=json.loads(line)
            except (json.JSONDecodeError,UnicodeDecodeError):
                errors.append({'type':'non_json_stdout','byte_length':len(line)});continue
            elapsed=stamp-start; first_event=first_event if first_event is not None else elapsed
            journal.write(json.dumps({'received_at_utc':when,'elapsed_seconds':elapsed,'event':event},ensure_ascii=False)+'\n');journal.flush()
            kind=event.get('type');events.append({'type':kind,'elapsed_seconds':elapsed})
            if kind=='thread.started':thread_id=event.get('thread_id')
            if kind=='turn.completed':usages.append(event.get('usage',{}))
            if kind in ('error','turn.failed'):errors.append(event)
            item=event.get('item',{});iid=item.get('id')
            if iid:
                record=items.setdefault(iid,{'id':iid,'type':item.get('type'),'first_seen_seconds':elapsed})
                record['last_seen_seconds']=elapsed;record['status']=item.get('status',kind)
                if kind=='item.started':record['started_seconds']=elapsed
                if kind=='item.completed':record['completed_seconds']=elapsed
        code=process.wait()
    duration=time.monotonic()-start;totals=usage_total(usages)
    for record in items.values():
        record['observed_duration_seconds']=record.get('completed_seconds',record['last_seen_seconds'])-record.get('started_seconds',record['first_seen_seconds'])
    summary={**meta,'ended_at_utc':utc(),'duration_seconds':duration,'process_exit_code':code,'thread_id':thread_id,
             'first_event_seconds':first_event,'event_count':len(events),'completed_turns':len(usages),'raw_usage_events':usages,
             **totals,'timed_out':timed_out,'usage_complete':bool(usages) and code==0 and not timed_out and not any(e.get('type')=='turn.failed' for e in errors),
             'errors':errors,'wall_throughput_tokens_per_second':totals['total_throughput_tokens']/duration if totals['total_throughput_tokens'] is not None else None,
             'wall_output_tokens_per_second':totals['output_tokens']/duration if totals['output_tokens'] is not None else None,
             'per_request_usage_available':False,'api_http_latency_available':False,
             'model_and_tier_confirmed_by_response':False,
             'reporting_limitations':['CLI supplies turn totals, not per-request HTTP timing or service-tier confirmation.','Failed or interrupted turns without usage are not assigned zero tokens.']}
    (output/'usage_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'item_timings.json').write_text(json.dumps(list(items.values()),ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'live_status.json').write_text(json.dumps({'status':'finished','duration_seconds':duration,'exit_code':code,'usage_complete':summary['usage_complete']},indent=2),encoding='utf-8')
    print(json.dumps({k:summary[k] for k in ('process_exit_code','duration_seconds','input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens','total_throughput_tokens','usage_complete')},ensure_ascii=False),flush=True)
    return summary

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('workdir','prompt','output'):p.add_argument('--'+key,type=Path,required=True)
    p.add_argument('--model',default='gpt-6.1-terra');p.add_argument('--reasoning',default='xhigh');p.add_argument('--tier',default='default');p.add_argument('--codex',default='codex');p.add_argument('--stage',default='extraction');p.add_argument('--attempt-reason',default='initial_run')
    a=p.parse_args();r=run(a.workdir,a.prompt,a.output,a.model,a.reasoning,a.tier,a.codex,a.stage,a.attempt_reason)
    raise SystemExit(r['process_exit_code'])

if __name__=='__main__':main()
