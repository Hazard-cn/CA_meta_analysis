"""Cloud-side idle protection requests. It never deletes unsynced runtime data."""
from pathlib import Path
import argparse,time,json
from guard_core import read,atomic_json
from coordinator import decide,request


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,required=True);ap.add_argument('--runtime',required=True)
    a=ap.parse_args();control=a.root/'recovery_guard';control.mkdir(exist_ok=True)
    observed=None;phase_since=time.time()
    while True:
        now=time.time();st=read(a.root/'status.json') if (a.root/'status.json').exists() else {}
        phase=st.get('status','starting');sig=(phase,st.get('batch'),len(st.get('completed',[])))
        if sig!=observed:observed=sig;phase_since=now
        lease=a.root/'checkpoint_client_lease.json'
        client_age=now-read(lease)['unix'] if lease.exists() else now-phase_since
        if phase=='complete':return
        if phase in ('awaiting_input','awaiting_verified_archive') and client_age>180:
            stop=a.root/'stop_after_batch'
            if not stop.exists():
                try:
                    with stop.open('x') as f:f.write('recovery_guard_client_lease_expired')
                except FileExistsError:pass
            request(control/'mcp_requests',a.runtime,str(st.get('batch')),'pause_new_dispatch_and_reconnect')
        if phase in ('awaiting_input','awaiting_verified_archive','boundary_paused','worker_failed','session_time_bound') and now-phase_since>=600:
            request(control/'mcp_requests',a.runtime,str(st.get('batch')),'freeze_archive_verify_then_release',
                    {'reason':'idle_or_failed_for_10_minutes','phase':phase,
                     'release_requires_fresh_quiescence_and_all_artifact_hashes_locally_verified':True})
        atomic_json(control/'lease_watchdog.json',{'unix':now,'phase':phase,'client_age_seconds':client_age,
            'phase_age_seconds':now-phase_since,'runtime_deleted':False})
        time.sleep(10)


if __name__=='__main__':main()
