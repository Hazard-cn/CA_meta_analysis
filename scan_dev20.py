import json,sys,os
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
import run_vl_tables
run_vl_tables.scan(json.load(open(sys.argv[1])))
