"""Explicitly requested local hidden credential input; key exists only in process memory."""
from pathlib import Path
from datetime import datetime,timezone
import ctypes,getpass,json,os,sys,time,warnings
import requests
ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'reports'/'production_blind25_20261124'
OUT.mkdir(parents=True,exist_ok=True)
def status(phase,**fields):
    (OUT/'vision_session_status.json').write_text(json.dumps({'phase':phase,'utc':datetime.now(timezone.utc).isoformat(),'pid':os.getpid(),**fields},ensure_ascii=False,indent=2),encoding='utf8')
def main():
    if not sys.stdin.isatty():raise RuntimeError('Interactive console required')
    ctypes.windll.kernel32.SetConsoleTitleW('CA 25篇盲测 | OpenAI 密钥仅在内存中使用')
    warnings.simplefilter('error',getpass.GetPassWarning)
    print('25篇盲测图值通道；接收方 api.openai.com。密钥不会显示，也不会保存到文件。',flush=True)
    status('waiting_for_local_input')
    key=getpass.getpass('请输入已有 OpenAI 项目密钥并按回车，空回车取消：').strip()
    if not key:status('cancelled');return
    try:
        session=requests.Session();session.trust_env=False
        response=session.get('https://api.openai.com/v1/models',headers={'Authorization':'Bearer '+key},timeout=30,allow_redirects=False)
        if response.status_code!=200:status('credential_check_failed',http_status=response.status_code);return
        models=sorted(x['id'] for x in response.json().get('data',[]))
        (OUT/'openai_available_models.json').write_text(json.dumps({'checked_utc':datetime.now(timezone.utc).isoformat(),'models':models},indent=2),encoding='utf8')
        status('ready_waiting_for_filtered_figure_jobs',credential_persisted=False)
        print('凭据验证通过。正在等待文本筛选后的目标图任务，请保持本窗口打开。',flush=True)
        while not (OUT/'START_VISION.json').exists():
            if (OUT/'STOP_NEW_REQUESTS').exists():status('stopped');return
            time.sleep(3)
        status('running_vision')
        from vision import run_queue
        run_queue(key,OUT)
        status('finished',credential_persisted=False)
    except (KeyboardInterrupt,EOFError):status('cancelled')
    except Exception as exc:status('stopped',error_type=type(exc).__name__)
    finally:
        key=None
        try:session.close()
        except Exception:pass
if __name__=='__main__':main()
