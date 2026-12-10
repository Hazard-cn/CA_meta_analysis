"""Bounded retries for transient Windows file-sharing locks, preserving old data."""
from pathlib import Path
import time


def replace_with_retry(source,target,attempts=20):
    for attempt in range(attempts):
        try:
            Path(source).replace(target)
            return
        except PermissionError:
            if attempt==attempts-1:raise
            time.sleep(min(.025*2**attempt,.5))
