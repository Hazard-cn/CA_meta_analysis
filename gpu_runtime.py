"""Register existing NVIDIA wheel DLLs only for the current local process."""
from pathlib import Path
import os,sys
_DLL_HANDLES=[]
def configure_gpu_dlls():
    if os.name!='nt':return []
    packages=Path(sys.prefix)/'Lib/site-packages'
    folders=sorted((packages/'nvidia').glob('*/bin'))
    folders += [packages/'paddle/libs']
    folders=[p for p in folders if p.is_dir()]
    for p in folders:_DLL_HANDLES.append(os.add_dll_directory(str(p)))
    os.environ['PATH']=os.pathsep.join(map(str,folders))+os.pathsep+os.environ.get('PATH','')
    return [str(p) for p in folders]
