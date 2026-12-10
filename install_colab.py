"""Pinned isolated Linux environment; run on Colab, not on the local Windows env."""
from pathlib import Path
import os,subprocess,sys,json,time


def main():
    if sys.platform!='linux':raise RuntimeError('Colab Linux installer only')
    root=Path('/content/ocr_v170_bootstrap');root.mkdir(exist_ok=True)
    venv=Path('/content/ocr_v181_env');env=os.environ.copy();env['PYTHONPATH']=str(root)
    def run(command,custom=None):
        print('Installing step',command[:4],flush=True)
        subprocess.run(command,check=True,env=custom)
    if not (root/'uv').exists():run([sys.executable,'-m','pip','install','--target',str(root),'uv'])
    if not (venv/'bin/python').exists():run([sys.executable,'-m','uv','venv','--python','3.12','--seed',str(venv)],env)
    py=str(venv/'bin/python')
    run([py,'-m','pip','install','paddlepaddle-gpu==3.3.0','-i','https://www.paddlepaddle.org.cn/packages/stable/cu126/'])
    run([py,'-m','pip','install','paddleocr[doc-parser]==3.7.0','paddlex==3.7.2','sentencepiece==0.2.1',
         'protobuf==6.33.4','pymupdf==1.27.2.2','openpyxl','beautifulsoup4','latex2mathml','psutil','nvidia-ml-py','Pillow','PyYAML'])
    run([py,'-m','pip','check'])
    code="import paddle,json,importlib.metadata as m; assert paddle.is_compiled_with_cuda(); paddle.set_device('gpu:0'); x=paddle.ones([64,64]); y=x@x; paddle.device.synchronize(); assert float(y[0,0])==64; d={'packages':{n:m.version(n) for n in ['paddleocr','paddlex','paddlepaddle-gpu','pymupdf']},'device':paddle.device.cuda.get_device_name(0)}; assert 'L4' in d['device']; print(json.dumps(d))"
    run([py,'-c',code])


if __name__=='__main__':main()
