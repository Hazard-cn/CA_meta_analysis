"""Resume one documented interrupted image request with the original idempotency key."""
import contextlib
import re
from unittest.mock import patch
from field_extract.library import read_json,save
from field_extract_visual import api


@contextlib.contextmanager
def resume(folder,selected):
    if len(selected)!=1:raise ValueError("Resume a single recorded interruption")
    pid=selected[0]
    failure=read_json(folder/"prediction_errors"/(pid+".json"))
    archived={read_json(p)["original_request"] for p in (folder/"transport_recoveries").glob(pid+"_*.json")}
    if "response.completed" not in failure.get("message","") and not archived:
        raise ValueError("No recorded interruption of a completion event")
    original=api.request
    def recover(paper,stage,model,prompt,items,cap,limit=16000):
        try:return original(paper,stage,model,prompt,items,cap,limit)
        except RuntimeError as exc:
            found=re.fullmatch(r"Unsettled prior request ([0-9a-f]{64})",str(exc))
            if paper!=pid or not found or (found[1] not in archived and "response.completed" not in failure.get("message","")):raise
            with api.ledger() as db:
                entry=db.execute("SELECT paper,stage,state FROM calls WHERE key=?",(found[1],)).fetchone()
            if entry!=(pid,stage,"pending"):raise
            # The first hold remains intact. The provider sees the identical scientific
            # payload and idempotency key. The retry has its own reservation and receipt.
            record=folder/"transport_recoveries"/(pid+"_"+found[1][:12]+".json")
            if not record.is_file():
                save(record,dict(paper=pid,stage=stage,original_request=found[1],error=failure,prior_cost_hold_preserved=True))
            return api._once(pid,stage,model,prompt,items,cap,limit,1)
    with patch("field_extract_visual.read.request",recover):yield
