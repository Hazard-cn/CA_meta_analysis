"""Call the frozen full-page scanner with the already tested CPU detector adapter."""
from pathlib import Path
import os, sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import paddle, paddlex
create=paddlex.create_model
def cpu_model(*args,**kwargs):
    assert kwargs.get('model_name')=='PP-DocLayoutV3'
    kwargs.update(device='cpu',engine_config={'run_mode':'paddle','cpu_threads':4})
    return create(*args,**kwargs)
paddlex.create_model=cpu_model
paddle.device.cuda.empty_cache=lambda:None
import scan_local
scan_local.main()
