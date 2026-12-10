"""Persistent local evidence-stage wrapper with exact subprocess receipts."""
import argparse,subprocess,time
from .util import ROOT,PAIRING_REPORT,write,sha256

MODULES={'ablation':'evaluate_ablation','audit':'audit_pairing_runs',
         'attribution':'attribute_pair_changes','traces':'trace_pairing_examples','protected':'protected_inputs'}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--stage',choices=MODULES,required=True);args=parser.parse_args()
    cmd=['C:/Python314/python.exe','-B','-m','extraction_v6.'+MODULES[args.stage]]+(['--verify'] if args.stage=='protected' else ['--version','v8'])
    log=PAIRING_REPORT/(args.stage+'_v8.log');start=time.monotonic()
    with log.open('w',encoding='utf8') as stream:
        result=subprocess.run(cmd,cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT)
    receipt={'stage':args.stage,'command':cmd,'exit_code':result.returncode,'seconds':time.monotonic()-start,
        'log':str(log),'log_sha256':sha256(log)}
    write(PAIRING_REPORT/(args.stage+'_v8.receipt.json'),receipt);print(receipt,flush=True)
    return result.returncode

if __name__=='__main__':raise SystemExit(main())
