import json,sys,os
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
import run_vl_tables
from crop_evidence import crop_table
run_vl_tables.crop_table=crop_table
if __name__=='__main__':run_vl_tables.scan(json.load(open(sys.argv[1])))
