"""Read only the local worker metadata before replacing a plugin cache."""
from contextlib import closing
import json
import sqlite3
import time

from engine import data_home
from diagnostics import process_alive


def readiness(root, check=process_alive):
    path = (root / "state.sqlite").resolve()
    if not path.is_file():
        return "ready"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        state = {key: json.loads(value) for key, value in db.execute(
            "SELECT key, value FROM kv WHERE key IN ('enabled','worker','worker_last_launch')")}
        if state.get("enabled") is True:
            return "enabled"
        worker = state.get("worker") or {}
        launch = state.get("worker_last_launch") or {}
        pending = db.execute("SELECT until FROM leases WHERE name='worker_launch'").fetchone()
        if pending and pending[0] > time.time():
            return "pending"
        for pid in {worker.get('pid'), launch.get('worker_pid')} - {None}:
            if check(pid) is not False:
                return "draining"
    return "ready"


if __name__ == "__main__":
    try:
        reason = readiness(data_home())
    except Exception:
        reason = "unknown"
    if reason != "ready":
        print("Upgrade stopped before cache replacement (" + reason + "). "
              "Pause the previous worker, wait for it to exit, then retry. "
              "If state is unreadable, check the data directory. Do not delete the database.")
        raise SystemExit(1)
    print("Local worker check passed.")
