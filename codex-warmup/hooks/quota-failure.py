"""Passive request-failure observation; structured confirmation happens later."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from auto_resume import observe

if __name__ == '__main__':
    if hasattr(sys.stdin, 'reconfigure'): sys.stdin.reconfigure(encoding='utf-8')
    try:
        raw = sys.stdin.read(262145)
        if len(raw) <= 262144:
            observe(json.loads(raw), caller_thread_id=os.environ.get('CODEX_THREAD_ID'))
    except Exception:
        pass
    print('{}')
