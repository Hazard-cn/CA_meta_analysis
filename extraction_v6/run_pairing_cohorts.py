"""Execute frozen manifests using the normal CLI, separate OS processes."""
import argparse,subprocess,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from .util import ROOT,PAIRING_REPORT,PAIRING_RUNS,write,sha256

SUITES=[('cohort1a','cohort1a','replay_observations','none'),('saved_response','saved_response','replay_observations','none'),
        ('cohort1b','cohort1b','replay_observations','none'),('cohort1b_a','cohort1b_ocr','interpret_ocr','none'),
        ('cohort2_b','cohort2','replay_observations','explicit_mean'),('cohort2_a','cohort2','interpret_ocr','explicit_mean'),
        ('cohort3_seeded','cohort3_seeded','interpret_ocr','explicit_mean'),('cohort3_full','cohort3_full','interpret_ocr','explicit_mean')]

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--version',required=True);parser.add_argument('--only',nargs='*');args=parser.parse_args()
    suites=[s for s in SUITES if not args.only or s[0] in args.only]
    def run(suite):
        name,manifest,mode,tier=suite;out=PAIRING_RUNS/(name+'_'+args.version);log=PAIRING_REPORT/(name+'_'+args.version+'.log')
        cmd=['C:/Python314/python.exe','-B','-m','extraction_v6.launch','--execution-mode','offline','--manifest',str(PAIRING_REPORT/'manifests'/(manifest+'.json')),
             '--table-mode',mode,'--figure-tier',tier,'--run-dir',str(out)]
        start=time.monotonic()
        with log.open('w',encoding='utf8') as stream:result=subprocess.run(cmd,cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT)
        receipt={'suite':name,'command':cmd,'exit_code':result.returncode,'run_dir':str(out),'log':str(log),'log_sha256':sha256(log),'seconds':time.monotonic()-start}
        write(PAIRING_REPORT/(name+'_'+args.version+'.receipt.json'),receipt);return receipt
    receipts=[]
    # Each process owns its PyMuPDF documents. No thread shares a document.
    with ThreadPoolExecutor(max_workers=3) as executor:
        for future in as_completed([executor.submit(run,s) for s in suites]):
            r=future.result();receipts.append(r);print(r['suite'],r['exit_code'],round(r['seconds'],1),flush=True)
    write(PAIRING_REPORT/('cohort_receipts_'+args.version+'.json'),receipts)
    return 1 if any(r['exit_code'] for r in receipts) else 0
if __name__=='__main__':raise SystemExit(main())
