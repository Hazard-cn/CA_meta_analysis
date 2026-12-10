from pathlib import Path
import json
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_general_v150_20261112'
cells=[]
def md(text):cells.append({'cell_type':'markdown','metadata':{},'source':text.splitlines(True)})
def code(text):cells.append({'cell_type':'code','metadata':{},'source':text.splitlines(True),'outputs':[],'execution_count':None})
md('# PaddleOCR-VL 1.6，L4，通用流程20篇开发测试\n\n这20篇是开发集。程序可据此优化，但不能把调优后的表现当作独立测试准确率。原始PDF和OCR输出保留，候选修订及待复核清单单独保存。当前入口限制20篇，不运行全库。\n\n配置：PaddleOCR 3.7.0、PaddleX 3.7.2、PaddlePaddle GPU 3.3.0、Python 3.12、CUDA 12.6、完整PaddleOCR-VL 1.6权重，NVIDIA L4。模型默认精度由程序记录，不擅自量化或强制FP16。')
code("""from pathlib import Path
import json,time,subprocess,sys,os,zipfile,hashlib
from datetime import datetime,timezone
from google.colab import drive
drive.mount('/content/drive')
PROJECT=Path('/content/drive/MyDrive/Meta/OCR_Representative20_20261112_final/OCR_General_v150_Dev20_20261112')
INPUT_ZIP=PROJECT/'dev20_input_v150_final.zip'
assert INPUT_ZIP.exists(), '请确认项目文件夹及最终输入包已上传。'
GPU=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total','--format=csv,noheader'],text=True).strip()
assert 'L4' in GPU, '本轮仅使用已确认的L4。'
print(GPU)
CU_BEFORE=-1.0 # @param {type:'number'}
RATE_CU_PER_HOUR=1.94 # @param {type:'number'}
OTHER_ACTIVE_SESSIONS=False # @param {type:'boolean'}
W=Path('/content/ocr_general_v150');W.mkdir(exist_ok=True)
with zipfile.ZipFile(INPUT_ZIP) as z:
    for n in z.namelist():assert (W/'input'/n).resolve().is_relative_to((W/'input').resolve())
    z.extractall(W/'input')
for rel,expected in json.loads((W/'input/SHA256SUMS.json').read_text()).items():
    assert hashlib.sha256((W/'input'/rel).read_bytes()).hexdigest()==expected, rel
session={'started_epoch':time.time(),'started_at':datetime.now(timezone.utc).isoformat(),'gpu':GPU,'balance_before_user_reported':CU_BEFORE if CU_BEFORE>=0 else None,'rate_cu_per_hour_user_reported':RATE_CU_PER_HOUR,'other_sessions_user_reported':OTHER_ACTIVE_SESSIONS}
(W/'session.json').write_text(json.dumps(session))
""")
md('## 安装和模型准备\n首次启动需要下载环境和模型。已有模型以SHA256校验后复用。准备完成后自动开始固定20篇，下一格持续显示进度，完成后才进入保存。默认在保存成功后释放L4，可在末格关闭该选项。')
code("""processes={}
stamp=W/'launch_pids.json'
if stamp.exists():
    for name,pid in json.loads(stamp.read_text()).items():
        command=Path('/proc')/str(pid)/'cmdline'
        assert not (command.exists() and ('input/'+name+'.py').encode() in command.read_bytes()), '已有任务正在运行，请勿重复启动。'
previous=W/('previous_metadata_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f'))
for name in ['worker_done.json','worker_started.json','install_done.json','model_download_done.json','results.zip','install.log','prefetch.log','supervisor.log','worker.log']:
    p=W/name
    if p.exists():
        previous.mkdir(exist_ok=True);p.rename(previous/name)
for name in ['install','prefetch','supervisor']:
    f=(W/(name+'.log')).open('w')
    processes[name]=subprocess.Popen([sys.executable,'-u',str(W/'input'/(name+'.py'))],stdout=f,stderr=subprocess.STDOUT)
stamp.write_text(json.dumps({name:p.pid for name,p in processes.items()}))
print('已启动环境准备；只处理固定20篇。')
""")
code("""last_status=None
while not (W/'worker_done.json').exists():
    p=W/'results/summary.json'
    try:
        s=json.loads(p.read_text()) if p.exists() else {}
    except json.JSONDecodeError:
        s={}
    status=('安装完成' if (W/'install_done.json').exists() else '准备环境',len(s.get('tables',[])))
    if status!=last_status:print(status,flush=True);last_status=status
    if processes['supervisor'].poll() is not None and not (W/'worker_done.json').exists():
        raise RuntimeError('任务未产生完成标记，请查看supervisor.log和worker.log；保留环境用于恢复。')
    time.sleep(15)
for name in ['install_done.json','worker_started.json','worker_done.json']:
    p=W/name
    print(name,p.read_text() if p.exists() else '尚未完成')
for name in ['install.log','worker.log']:
    p=W/name
    if p.exists():print(name,p.read_text(errors='replace')[-2500:])
""")
md('## 保存、余额与释放\n以下单元必须在运行完成后执行。输出首先复制到新建的时间戳文件夹并核对SHA256。勾选释放后，会在保存成功后删除当前临时运行环境；Drive文件保留。结构通过和自动文字匹配不代表已经逐项核验原文。')
code("""CU_AFTER=-1.0 # @param {type:'number'}
BALANCE_ADJUSTED=False # @param {type:'boolean'}
AUTO_RELEASE_AFTER_SAVE=True # @param {type:'boolean'}
done=json.loads((W/'worker_done.json').read_text())
assert done['status'] in ('complete','partial_failure'), done
source=W/'results.zip';assert hashlib.sha256(source.read_bytes()).hexdigest()==done['sha256']
import shutil
destination=PROJECT/('notebook_run_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S'))
destination.mkdir(exist_ok=False)
shutil.copyfile(source,destination/'raw_results.zip')
assert hashlib.sha256((destination/'raw_results.zip').read_bytes()).hexdigest()==done['sha256']
elapsed=time.time()-session['started_epoch']
cost={'elapsed_seconds':elapsed,'estimated_cu':elapsed/3600*RATE_CU_PER_HOUR,'balance_before':session['balance_before_user_reported'],'balance_after':CU_AFTER if CU_AFTER>=0 else None,'other_sessions':OTHER_ACTIVE_SESSIONS,'balance_adjusted':BALANCE_ADJUSTED}
cost['account_balance_change']=session['balance_before_user_reported']-CU_AFTER if session['balance_before_user_reported'] is not None and CU_AFTER>=0 else None
cost['approximate_task_cu']=cost['account_balance_change'] if not OTHER_ACTIVE_SESSIONS and not BALANCE_ADJUSTED else None
(destination/'time_and_compute_units.json').write_text(json.dumps(cost,ensure_ascii=False,indent=2))
print(destination,done,cost)
if AUTO_RELEASE_AFTER_SAVE:
    drive.flush_and_unmount()
    from google.colab import runtime
    runtime.unassign()
""")
nb={'cells':cells,'metadata':{'colab':{'name':'PaddleOCR_VL16_L4_General_Dev20_v150.ipynb'},'kernelspec':{'display_name':'Python 3','name':'python3'},'language_info':{'name':'python'},'accelerator':'GPU'},'nbformat':4,'nbformat_minor':5}
for i,c in enumerate(cells):c['id']='general-v150-'+str(i)
p=OUT/'PaddleOCR_VL16_L4_General_Dev20_v150.ipynb';p.write_text(json.dumps(nb,ensure_ascii=False,indent=2),encoding='utf-8');print(p)
