#!/usr/bin/env python3
"""Root-owned approximate UTC-month EC2 runtime allowance.

Persist on root EBS across normal stops. A failed check powers off via systemd.
The meter cannot prevent a fresh boot or costs from other AWS resources.
"""
import datetime as dt
import json
import math
import os
import pathlib
import sys
import tempfile

STATE = pathlib.Path("/var/lib/dev-runtime/usage.json")
INTERVAL = 60

def accrue(previous, now, uptime, boot_id):
    month = now.strftime("%Y-%m")
    if not math.isfinite(uptime) or uptime < 0 or not boot_id:
        raise ValueError("invalid boot clock")
    if previous is None:
        # Include provisioning time before the meter was first installed.
        total = uptime
    else:
        old_month = previous["month"]
        old_total = previous["seconds"]
        old_uptime = previous["uptime"]
        if (not isinstance(old_month, str) or len(old_month) != 7
                or not all(isinstance(x, (int, float)) and math.isfinite(x) and x >= 0
                           for x in (old_total, old_uptime))
                or not isinstance(previous["boot_id"], str) or month < old_month):
            raise ValueError("invalid ledger or clock rollback")
        same_boot = previous["boot_id"] == boot_id
        delta = uptime - old_uptime if same_boot else uptime + INTERVAL
        if delta < 0:
            raise ValueError("boot clock rollback")
        # On a UTC-month transition, conservatively charge any unrecorded delta
        # up to the current month's elapsed wall-clock time plus one interval.
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        total = old_total + delta if month == old_month else min(delta, (now-start).total_seconds()+INTERVAL)
    return {"month": month, "seconds": total, "uptime": uptime, "boot_id": boot_id}

def atomic_save(state):
    fd, path = tempfile.mkstemp(dir=STATE.parent)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(state, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(path, STATE)
        directory = os.open(STATE.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(path):
            os.unlink(path)

def main():
    limit = int(sys.argv[1])
    if not 1 <= limit <= 60:
        raise ValueError("bad runtime limit")
    # Missing state is valid only during the one-time bootstrap initialization.
    if len(sys.argv) == 3 and sys.argv[2] == "--initialize" and not STATE.exists():
        previous = None
    else:
        previous = json.loads(STATE.read_text())
        if not isinstance(previous, dict):
            raise ValueError("invalid ledger")
    boot = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    uptime = float(pathlib.Path("/proc/uptime").read_text().split()[0])
    current = accrue(previous, dt.datetime.now(dt.timezone.utc), uptime, boot)
    atomic_save(current)
    print(f"UTC-month running hours: {current['seconds']/3600:.2f} / {limit}", flush=True)
    return 1 if current["seconds"] >= limit*3600 else 0

if __name__ == "__main__":
    sys.exit(main())
