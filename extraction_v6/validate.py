"""Persist final zero-network engineering evidence under the allowed run folder."""
import ast
import io
import json
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from .util import CODE, RUN, PROVISIONAL, read, sha256, write, textfile, packed
from .offline import network_denied

def main():
    start=time.monotonic();stream=io.StringIO()
    with network_denied() as attempts,redirect_stdout(stream),redirect_stderr(stream):
        suite=unittest.defaultTestLoader.discover(str(CODE),pattern='test*.py',top_level_dir=str(CODE.parent))
        result=unittest.TextTestRunner(stream=stream,verbosity=2).run(suite)
    ast_files=sorted(CODE.rglob('*.py'))
    for path in ast_files: ast.parse(path.read_text('utf8'),str(path))
    copied=read(CODE/'legacy/COPY_MANIFEST.json')
    unchanged=all(sha256(r['source'])==r['source_sha256'] for r in copied)
    data={'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),
          'passed':result.wasSuccessful(),'network_attempts':len(attempts),'provider_calls':0,'spend_usd':0,
          'ast_files_parsed':len(ast_files),'copied_originals_unchanged':unchanged,
          'seconds':time.monotonic()-start,'output':'tests/TEST_RESULTS.txt',**PROVISIONAL}
    textfile(RUN/'tests/TEST_RESULTS.txt',stream.getvalue())
    write(RUN/'tests/TEST_RESULTS.json',data)
    print(packed(data))
    return 0 if result.wasSuccessful() and unchanged and not attempts else 1

if __name__=='__main__':raise SystemExit(main())
