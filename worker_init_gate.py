"""Stagger model construction without changing the frozen OCR worker or tensors."""
from pathlib import Path
import argparse,json,os,runpy,time

def gated_constructor(constructor,paddle,ready,go,timeout):
    def construct(*args,**kwargs):
        begin=time.monotonic();model=constructor(*args,**kwargs)
        paddle.device.synchronize();paddle.device.cuda.empty_cache()
        info={'pid':os.getpid(),'model_constructor_seconds':time.monotonic()-begin,
            'memory_allocated_bytes':paddle.device.cuda.memory_allocated(),
            'memory_reserved_bytes':paddle.device.cuda.memory_reserved(),
            'model_returned_unchanged':True}
        tmp=ready.with_suffix('.tmp');tmp.write_text(json.dumps(info,indent=2));tmp.replace(ready)
        deadline=time.monotonic()+timeout
        while not go.exists():
            if time.monotonic()>deadline:raise TimeoutError('model initialization barrier expired')
            time.sleep(.05)
        return model
    return construct

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--script',type=Path,required=True)
    ap.add_argument('--ready',type=Path,required=True);ap.add_argument('--go',type=Path,required=True)
    ap.add_argument('--timeout',type=float,default=600);a=ap.parse_args()
    import paddle,paddleocr
    original=paddleocr.PaddleOCRVL
    paddleocr.PaddleOCRVL=gated_constructor(original,paddle,a.ready,a.go,a.timeout)
    try:runpy.run_path(str(a.script),run_name='__main__')
    finally:paddleocr.PaddleOCRVL=original

if __name__=='__main__':main()
