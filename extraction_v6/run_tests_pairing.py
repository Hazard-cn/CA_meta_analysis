"""Run all v6 tests with sockets denied and scratch on the authorized D drive."""
import json,tempfile,time,unittest,sys
from pathlib import Path
from unittest.mock import patch
from .util import ROOT,PAIRING_RUNS,PAIRING_REPORT,write
from .offline import network_denied

def main():
    scratch=PAIRING_RUNS/'test_scratch';scratch.mkdir(parents=True,exist_ok=True)
    original=tempfile.TemporaryDirectory
    def temporary(*a,**kw):kw['dir']=scratch;return original(*a,**kw)
    suite=unittest.defaultTestLoader.discover(str(ROOT/'extraction_v6'),pattern='test*.py',top_level_dir=str(ROOT))
    start=time.monotonic()
    with (PAIRING_REPORT/'test_results.txt').open('w',encoding='utf8') as stream,network_denied() as attempts,patch('tempfile.TemporaryDirectory',side_effect=temporary):
        result=unittest.TextTestRunner(stream=stream,verbosity=2).run(suite)
    summary={'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'skipped':len(result.skipped),
             'successful':result.wasSuccessful(),'seconds':time.monotonic()-start,'network_attempts':len(attempts),'provider_calls':0}
    write(PAIRING_REPORT/'test_results.json',summary);print(json.dumps(summary));return 0 if result.wasSuccessful() else 1

if __name__=='__main__':raise SystemExit(main())
