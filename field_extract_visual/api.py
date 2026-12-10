"""Image-only requests for the original-page extraction path, sharing the project USD ledger."""
import json
import sqlite3
import time
from contextlib import closing,contextmanager
from datetime import datetime,timezone
from field_extract.library import REPORT,digest

RATES={"gpt-6-luna":(.10,.01,.125,.50),"gpt-6.2-sol":(2,.10,2.5,10)}
class IncompleteVisual(ValueError):pass
class TransientHTTP(RuntimeError):pass

@contextmanager
def ledger():
    with closing(sqlite3.connect(REPORT/"gpt_vision.sqlite3",timeout=45)) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS calls(key TEXT PRIMARY KEY,paper TEXT,stage TEXT,state TEXT,held REAL,spent REAL,started TEXT,elapsed REAL,receipt TEXT)")
        yield db

def request(pid,stage,model,prompt,items,cap,limit=16000):
    raise PermissionError("Retired mixed-use OpenAI transport. Use fixed image transcription only.")


def _once(pid,stage,model,prompt,items,cap,limit,attempt):
    return request(pid,stage,model,prompt,items,cap,limit)
