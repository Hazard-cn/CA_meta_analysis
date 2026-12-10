"""Deterministic, bounded MCP recovery requests, with no credential handling."""
import hashlib,json,time
from pathlib import Path
from guard_core import atomic_json,read


def decide(observation):
    o=observation
    if o.get('runtime_confirmed_missing'):
        return 'recreate_runtime_and_restore_checkpoints' if o.get('runtime_recreations',0)<2 else 'stop_and_report_budget_exhausted'
    if not o.get('connection_available'):
        return 'refresh_connection_and_recover_archives' if o.get('connection_retries',0)<3 else 'pause_dispatch_preserve_unmirrored_outputs'
    if o.get('archive_ready_unverified',0):return 'recover_existing_archives_first'
    if o.get('bridge_error') in ('file_lock','connection'):
        return 'restart_owned_bridge' if o.get('bridge_restarts',0)<3 else 'pause_dispatch_preserve_unmirrored_outputs'
    if o.get('bridge_error') or o.get('hash_conflict'):return 'stop_for_integrity_review'
    if o.get('active_workers')==0 and o.get('idle_seconds',0)>=600:
        return 'freeze_archive_verify_then_release'
    if o.get('idle_seconds',0)>=180 and o.get('phase') in ('awaiting_input','awaiting_verified_archive'):
        return 'pause_new_dispatch_and_reconnect'
    return 'continue'


def request(root,runtime,incident,action,details=None):
    key=hashlib.sha256((runtime+'\n'+incident+'\n'+action).encode()).hexdigest()
    p=Path(root)/(key+'.json')
    if p.exists():return read(p)
    d={'id':key,'runtime':runtime,'incident':incident,'action':action,'created_unix':time.time(),
       'details':details or {},'status':'requested','credentials_archived':False}
    atomic_json(p,d);return d
