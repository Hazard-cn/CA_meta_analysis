"""Retry documented transient failures after a locked production batch has drained."""
import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from field_extract.library import read_json
from .blind_round import BASE
from .transport_retry import interrupted as interrupted_transport


def recover(number):
    folder=BASE/f"round{number}"
    ids=set(read_json(folder/"lock.json")["ids"])
    def retry(error):
        pid=error.stem
        if pid not in ids or (folder/"predictions"/pid/"counts.json").exists():return
        message=read_json(error).get("message","")
        interrupted=interrupted_transport(message) or any((folder/"transport_recoveries").glob(pid+"_*.json"))
        retryable=interrupted or any(code in message for code in ("429","500","502","503","504","520"))
        if not retryable:return
        args=[sys.executable,"-B","-X","utf8","-m","field_validation.run_predictions","--round",str(number),"--ids",pid]
        if interrupted:args.append("--resume-stream")
        subprocess.run(args,check=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(retry,(folder/"prediction_errors").glob("*.json")))

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True)
    recover(ap.parse_args().round)
