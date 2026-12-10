"""Interactive one-process key; never persisted, logged, or passed on command line."""
import ctypes,getpass,os,sys,warnings
from common import *
from vision_compact import run,prepare
def status(phase,**kw):save(OUT/'vision_secure_status.json',{'phase':phase,'utc':utc(),'pid':os.getpid(),'credential_persisted':False,**kw})
def main():
    if not sys.stdin.isatty():raise RuntimeError('Local interactive secure input required')
    ctypes.windll.kernel32.SetConsoleTitleW('CA 图值控费补测 | 上限 $1.00')
    warnings.simplefilter('error',getpass.GetPassWarning);prepare();status('waiting_for_local_input')
    print('本次仅补测 6 篇的 12 张图。OpenAI 新增费用硬上限 $1.00。密钥只保存在本进程内存中。',flush=True)
    key=getpass.getpass('请在本机输入已有 OpenAI 密钥并按回车，输入不回显；空回车取消：').strip()
    if not key:status('cancelled');return
    try:status('running');run(key);status('finished',budget=Budget().totals())
    except Exception as e:status('stopped',error_type=type(e).__name__)
    finally:key=None
if __name__=='__main__':main()
