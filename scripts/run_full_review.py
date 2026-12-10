"""Audit a completed or partial extraction in a new, metered source-review copy.

Never replaces the input, changes validator rules, or treats process exit zero
as scientific completion. Each new review attempt has its own telemetry path.
"""
from pathlib import Path
from datetime import datetime,timezone
import argparse,csv,hashlib,json,shutil
from contextlib import redirect_stdout
from io import StringIO
from metered_codex import run
from cost_aware_io import compact_validate,PACKAGE
from evidence_contract import RELEASE_VERSION

def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def prepare(source,output):
 source=Path(source).resolve(strict=True);output=Path(output).resolve()
 if output==source or source in output.parents or output in source.parents:
  raise ValueError('Review output must be independent of the source dataset')
 if output.exists():raise FileExistsError(output)
 output.mkdir(parents=True);paper=output/'paper';paper.mkdir();before=output/'before';before.mkdir()
 manifest={}
 for p in source.iterdir():
  if p.is_file() and p.suffix.lower() in ('.csv','.json','.md','.py'):
   shutil.copy2(p,paper/p.name);shutil.copy2(p,before/p.name);manifest[p.name]=digest(p)
  elif p.is_dir() and p.name in ('source','source_index','semantic_input'):
   shutil.copytree(p,paper/p.name)
 review=json.loads((paper/'paper_review.json').read_text(encoding='utf-8-sig'))
 review['release_version']=RELEASE_VERSION
 (paper/'paper_review.json').write_text(json.dumps(review,ensure_ascii=False,indent=2),encoding='utf-8')
 frozen={p.relative_to(paper).as_posix():digest(p) for name in ('source','source_index','semantic_input') for p in (paper/name).rglob('*') if p.is_file()}
 record={'source':str(source),'paper':str(paper),'created_at_utc':datetime.now(timezone.utc).isoformat(),'source_hashes':manifest,'review_source_hashes':frozen,'release_version':RELEASE_VERSION,'default_service_tier':'default','analysis_ready':False}
 (output/'review_preparation.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
 with redirect_stdout(StringIO()):summary=compact_validate(paper,output/'before_validation')
 text=(PACKAGE/'prompts/full_text_review_zh.md').read_text(encoding='utf-8')
 text+=f'\n本篇目录：{paper}\n只读发行包：{PACKAGE}\n初始完整校验：{output / "before_validation/full_validation.json"}\n初始行数及问题计数：'+json.dumps({k:summary[k] for k in ('row_counts','issue_counts')},ensure_ascii=False)
 (output/'review_prompt.md').write_text(text,encoding='utf-8')
 return output

def execute(folder):
 folder=Path(folder).resolve(strict=True);record=json.loads((folder/'review_preparation.json').read_text(encoding='utf-8'))
 source=Path(record['source']);paper=folder/'paper'
 for name,s in record['source_hashes'].items():
  if digest(source/name)!=s:raise ValueError('Protected input changed before review')
 for name,s in record['review_source_hashes'].items():
  if digest(paper/name)!=s:raise ValueError('Frozen review source changed before review')
 usage=run(paper,folder/'review_prompt.md',folder/'telemetry/full_review_01',tier='default',stage='full_text_review',attempt_reason='complete_remaining_full_workflow')
 with redirect_stdout(StringIO()):validation=compact_validate(paper,folder/'after_validation')
 for name,s in record['source_hashes'].items():
  if digest(source/name)!=s:raise ValueError('Protected input changed during review')
 for name,s in record['review_source_hashes'].items():
  if digest(paper/name)!=s:raise ValueError('Frozen review source changed during review')
 status={'usage':usage,'validation':validation,'review_summary_present':(paper/'full_review_summary.json').exists(),'completion_requires_source_audit':True,'source_accuracy_verified':False,'analysis_ready':False}
 (folder/'review_execution.json').write_text(json.dumps(status,ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps({'process_exit_code':usage['process_exit_code'],'extraction_complete':validation['extraction_complete'],'review_summary_present':status['review_summary_present']},ensure_ascii=False))
 return usage['process_exit_code']

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input-dir',type=Path);p.add_argument('--output-dir',type=Path);p.add_argument('--prepared-dir',type=Path);p.add_argument('--execute',action='store_true');a=p.parse_args()
 if not a.prepared_dir and (not a.input_dir or not a.output_dir):p.error('Provide input-dir and new output-dir, or prepared-dir')
 folder=a.prepared_dir or prepare(a.input_dir,a.output_dir)
 if a.execute:return execute(folder)
 print(folder);return 0
if __name__=='__main__':raise SystemExit(main())
