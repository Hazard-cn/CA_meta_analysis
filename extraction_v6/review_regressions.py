"""Save per-finding regression outcomes without any provider access."""
import argparse
import io
import unittest
from .offline import network_denied
from .util import RUN, write, textfile, packed

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--round',choices=['r1','r2'],default='r1');parser.add_argument('--stage',choices=['before','after'],required=True)
    args=parser.parse_args();stream=io.StringIO()
    class Results(unittest.TextTestResult):
        def __init__(self,*a,**kw): super().__init__(*a,**kw);self.outcomes={}
        def startTest(self,test): super().startTest(test);self.outcomes[test.id()]='PASS'
        def addFailure(self,test,err): super().addFailure(test,err);self.outcomes[test.id()]='FAIL'
        def addError(self,test,err): super().addError(test,err);self.outcomes[test.id()]='ERROR'
        def addSubTest(self,test,subtest,err):
            super().addSubTest(test,subtest,err)
            if err is not None:self.outcomes[test.id()]='FAIL' if issubclass(err[0],test.failureException) else 'ERROR'
    with network_denied() as attempts:
        suite=unittest.defaultTestLoader.loadTestsFromName('extraction_v6.test_review_'+args.round)
        result=unittest.TextTestRunner(stream=stream,verbosity=2,resultclass=Results).run(suite)
    data={'stage':args.stage,'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),
          'outcomes':result.outcomes,'network_attempts':len(attempts),'provider_calls':0,'spend_usd':0}
    write(RUN/('fix_'+args.round)/('regressions_'+args.stage+'.json'),data)
    textfile(RUN/('fix_'+args.round)/('regressions_'+args.stage+'.txt'),stream.getvalue())
    print(packed(data))
    return 0 if result.wasSuccessful() else 1

if __name__=='__main__':raise SystemExit(main())
