"""Executed by MySQL Shell 9.5 on an encrypted staging volume."""
import datetime
import os
from pathlib import Path
import re
import shutil

from mysqlsh import globals

session = globals.session
util = globals.util
root = Path("/archive")
schema = os.environ["SCHEMA"]
if schema not in {"govbiz_core", "govbiz_catalog", "govbiz_ops"}:
    raise RuntimeError("Unknown backup schema")


def query(statement):
    return session.run_sql(statement).fetch_one()[0]


def archive():
    if query("SELECT @@gtid_mode") != "ON" or not query("SELECT @@log_bin"):
        raise RuntimeError("GTID and binary logging are required")
    if not query(f"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='{schema}'"):
        raise RuntimeError("Empty source schema")
    day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    previous = sorted(p for p in root.glob("????-??-??") if (p / "full/@.done.json").exists())
    if previous:
        # Finish the preceding chain before rotating to a new full backup.
        logs = previous[-1] / "logs"
        options = {} if logs.is_dir() and any(logs.iterdir()) else {"since": str(previous[-1] / "full")}
        util.dump_binlogs(str(logs), options)
    today = root / day
    if not (today / "full/@.done.json").exists():
        temp = root / "pending"
        if temp.exists():
            shutil.rmtree(temp)
        util.dump_instance(str(temp), {"threads": 2, "consistent": True})
        today.mkdir(exist_ok=True)
        temp.rename(today / "full")
    for old in previous[:-2]:
        if (old / "uploaded").exists():
            shutil.rmtree(old)


def restore():
    stop = os.environ["STOP_AFTER"]
    folder = root / datetime.date.fromisoformat(os.environ["ARCHIVE_DATE"]).isoformat()
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[1-9][0-9]*", stop):
        raise RuntimeError("Expected an exact GTID")
    if query("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name NOT IN "
             "('mysql','information_schema','performance_schema','sys')"):
        raise RuntimeError("Restore requires an empty instance")
    session.run_sql("SET GLOBAL local_infile=ON")
    try:
        util.load_dump(str(folder / "full"), {"loadUsers": False, "skipBinlog": True, "threads": 2,
                       "updateGtidSet": "append", "progressFile": "/tmp/load-progress.json"})
    finally:
        session.run_sql("SET GLOBAL local_infile=OFF")
    uuid, number = stop.split(":")
    if query(f"SELECT GTID_SUBSET('{stop}',@@gtid_executed)"):
        raise RuntimeError("Choose an earlier backup")
    util.load_binlogs(str(folder / "logs"), {"stopAfter": stop})
    if (not query(f"SELECT GTID_SUBSET('{stop}',@@gtid_executed)")
            or query(f"SELECT GTID_SUBSET('{uuid}:{int(number)+1}',@@gtid_executed)")
            or not query(f"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='{schema}'")):
        raise RuntimeError("Restore boundary not verified")
    print("Verified", schema, stop)


if os.environ.get("STOP_AFTER") is not None:
    restore()
else:
    archive()
