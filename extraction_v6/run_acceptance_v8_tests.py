"""Record per-test before/after results with denied sockets."""
import argparse,json,time,unittest,importlib.util,sys,subprocess
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from .offline import network_denied
from .util import ROOT,PAIRING_REPORT,write,sha256

class EvidenceResult(unittest.TextTestResult):
    def __init__(self,*a,**kw):super().__init__(*a,**kw);self.outcomes={}
    def addSuccess(self,test):super().addSuccess(test);self.outcomes[test.id()]='PASS'
    def addFailure(self,test,err):super().addFailure(test,err);self.outcomes[test.id()]='FAIL'
    def addError(self,test,err):super().addError(test,err);self.outcomes[test.id()]='ERROR'
    def addSubTest(self,test,subtest,err):
        super().addSubTest(test,subtest,err)
        if err:self.outcomes[test.id()]='FAIL'

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--stage',required=True);parser.add_argument('--baseline-code');args=parser.parse_args()
    test_path=ROOT/'extraction_v6/test_acceptance_v8.py'
    stack=ExitStack()
    if args.baseline_code:
        import extraction_v6
        baseline=Path(args.baseline_code).resolve()
        # offline imports pipeline/assembly transitively. Retain only byte-identical
        # utility/deny primitives; reload all runtime modules from the v7 snapshot.
        for name,m in list(sys.modules.items()):
            file=getattr(m,'__file__',None)
            old=baseline/Path(file).resolve().relative_to(ROOT) if file and Path(file).resolve().is_relative_to(ROOT) else None
            if name.startswith('extraction_v6.') and old and old.is_file() and sha256(file)!=sha256(old):
                sys.modules.pop(name,None)
                parent,_,leaf=name.rpartition('.')
                if parent in sys.modules and hasattr(sys.modules[parent],leaf):delattr(sys.modules[parent],leaf)
        extraction_v6.__path__=[str(baseline/'extraction_v6')]
        if 'extraction_v6.legacy' in sys.modules:sys.modules['extraction_v6.legacy'].__path__=[str(baseline/'extraction_v6/legacy')]
        spec=importlib.util.spec_from_file_location('extraction_v6.test_acceptance_v8',test_path)
        module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
        extraction_v6.test_acceptance_v8=module
        original=subprocess.run
        def baseline_cli(cmd,*a,**kw):
            if isinstance(cmd,list) and '-m' in cmd and 'extraction_v6.launch' in cmd:
                ix=cmd.index('extraction_v6.launch')
                setup='import extraction_v6,extraction_v6.util,extraction_v6.legacy.flag_rules,runpy; extraction_v6.__path__='+repr([str(baseline/'extraction_v6')])+'; extraction_v6.legacy.__path__='+repr([str(baseline/'extraction_v6/legacy')])+"; runpy.run_module('extraction_v6.launch',run_name='__main__')"
                cmd=[cmd[0],'-B','-c',setup,*cmd[ix+1:]]
            return original(cmd,*a,**kw)
        stack.enter_context(patch('subprocess.run',side_effect=baseline_cli))
    suite=unittest.defaultTestLoader.loadTestsFromName('extraction_v6.test_acceptance_v8')
    start=time.monotonic()
    with stack,network_denied() as attempts,(PAIRING_REPORT/('fix_tests_'+args.stage+'.txt')).open('w',encoding='utf8') as stream:
        result=unittest.TextTestRunner(stream=stream,verbosity=2,resultclass=EvidenceResult).run(suite)
    summary={'stage':args.stage,'test_source_sha256':sha256(test_path),'baseline_code':args.baseline_code,'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'outcomes':result.outcomes,'network_attempts':len(attempts),'provider_calls':0,'seconds':time.monotonic()-start}
    write(PAIRING_REPORT/('fix_tests_'+args.stage+'.json'),summary);print(json.dumps(summary))
    return 0 if result.wasSuccessful() else 1

if __name__=='__main__':raise SystemExit(main())
