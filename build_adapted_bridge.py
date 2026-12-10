"""Reproducibly adapt connection classification without changing the frozen copy."""
from pathlib import Path
import hashlib,json

root=Path(__file__).resolve().parent
source=(root/'baseline/prefetch_bridge.py').read_text(encoding='utf-8')
source=source.replace('from pathlib import Path,PurePosixPath\n',
    'from pathlib import Path,PurePosixPath\nimport sys\nsys.path.insert(0,str(Path(__file__).resolve().parent/"baseline"))\n',1)
old="    if t.get_json(root+'/code/mcp_plan.json')!=plan:raise ValueError('runtime plan differs from frozen local plan')"
new="    remote_plan=t.get_json(root+'/code/mcp_plan.json')\n    if remote_plan is None:raise RuntimeError('runtime plan endpoint unavailable; refresh MCP connection')\n    if remote_plan!=plan:raise ValueError('runtime plan differs from frozen local plan')"
assert source.count(old)==1
dest=root/'adapted_prefetch_bridge.py';dest.write_text(source.replace(old,new),encoding='utf-8')
sums=json.loads((root/'ADAPTED_SHA256.json').read_text(encoding='utf-8'))
sums[dest.name]=hashlib.sha256(dest.read_bytes()).hexdigest()
(root/'ADAPTED_SHA256.json').write_text(json.dumps(sums,indent=2),encoding='utf-8')
print(json.dumps({'adapted_bridge':dest.name,'sha256':sums[dest.name]}))
