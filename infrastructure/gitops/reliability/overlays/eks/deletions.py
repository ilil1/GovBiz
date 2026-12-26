"""Read MySQL Shell archives in the pinned backup image. Never replay SQL or print row data."""
import json
import os
from pathlib import Path
import re
import subprocess


def decode(path):
    # Stream a single compressed segment. Do not forward mysqlbinlog output (including errors) to Pod logs.
    command = ["/usr/libexec/mysqlsh/mysqlbinlog", "--no-defaults", "--verify-binlog-checksum",
               "--base64-output=DECODE-ROWS", "--verbose", "-"]
    with subprocess.Popen(["zstd", "-dc", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as packed:
        with subprocess.Popen(command, stdin=packed.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as log:
            packed.stdout.close()
            for line in log.stdout:
                yield line.decode("utf-8", errors="replace").rstrip("\r\n")
            if log.wait() or packed.wait():
                raise ValueError("Could not decode or verify a binary log segment")


def transactions(lines, schema):
    """Emit GTID, commit time and exact row count for each transaction, including non-deletions."""
    target = f"### DELETE FROM `{schema}`.`support_program`"
    gtid = timestamp = None
    rows = 0
    opened = False
    event = ""
    for line in lines:
        if line.startswith("# at "):
            event = ""
        elif line.startswith("#") and " end_log_pos " in line:
            event = line
        elif line.startswith("# original_commit_timestamp="):
            if timestamp is not None:
                raise ValueError("Incomplete transaction before the next GTID")
            timestamp = int(line.split("=", 1)[1].split()[0])
        elif line.startswith("SET @@SESSION.GTID_NEXT=") and "'AUTOMATIC'" not in line:
            if not timestamp or gtid:
                raise ValueError("Missing commit timestamp or GTID")
            gtid = line.split("'")[1]
        elif line == "BEGIN":
            if not gtid or opened:
                raise ValueError("Unexpected transaction start")
            opened = True
        elif line == "/*!*/;" and gtid and not opened and "\tQuery\t" in event:
            # Standalone DDL commits at the end of the query, without a separate Xid event.
            yield gtid, timestamp, 0
            gtid = timestamp = None
        elif line == target:
            if not opened or "Delete_rows: table id " not in event:
                raise ValueError("Unexpected delete outside a row transaction")
            rows += 1
        elif line == "COMMIT/*!*/;":
            if not (gtid and opened and "Xid = " in event):
                raise ValueError("Missing transaction boundary")
            yield gtid, timestamp, rows
            gtid = timestamp = None
            rows, opened = 0, False
    if timestamp is not None:
        raise ValueError("Incomplete binlog transaction")


def metadata(path):
    return json.loads(path.read_text(encoding="utf-8"))


def scan(folder, schema):
    full = metadata(folder / "full/@.json")
    logs = folder / "logs"
    server = full["source"]["sysvars"]["server_uuid"]
    cursor = full["source"]["binlog"]
    # The deployed databases each have one writer and a contiguous, untagged GTID history.
    boundary = re.fullmatch(re.escape(server) + r":1(?:-([1-9][0-9]*))?", cursor["gtidExecuted"])
    if (schema not in ("govbiz_core", "govbiz_catalog") or schema not in full["schemas"]
            or not full["consistent"] or full["gtidExecutedInconsistent"] or not metadata(folder / "full/@.done.json")
            or not boundary or full["gtidExecuted"] != cursor["gtidExecuted"]
            or metadata(logs / "@.binlog.info.json")["source"]["serverUuid"] != server):
        raise ValueError("Inconsistent full backup or unsupported GTID history")
    previous = int(boundary[1] or 1)
    results = []
    batches = sorted(p for p in logs.iterdir() if p.is_dir())
    if not batches:
        raise ValueError("No archived binlog batches")
    for batch in batches:
        manifest = metadata(batch / "@.binlog.json")
        variables = manifest["source"]["sysvars"]
        if (manifest["startFrom"] != cursor or not metadata(batch / "@.binlog.done.json")
                or variables["server_uuid"] != server or variables["binlog_format"] != "ROW"
                or not manifest["binlogs"]):
            raise ValueError("Incomplete, discontinuous or unsupported binlog archive")
        for name in manifest["binlogs"]:
            base = manifest["basenames"][name]
            if not re.fullmatch(r"binlog\.[0-9]+", base):
                raise ValueError("Unexpected binlog filename")
            info = metadata(batch / (base + ".json"))
            path = batch / (base + ".zst")
            if (info["binlog"] != name or info["extension"] != ".zst" or info["compression"] != "zstd"
                    or path.stat().st_size != info["fileBytes"]):
                raise ValueError("Inconsistent binlog segment")
            for gtid, committed_us, rows in transactions(decode(path), schema):
                if gtid != f"{server}:{previous + 1}":
                    raise ValueError("GTID gap, duplicate or changed source")
                if rows:
                    results.append(dict(previous=f"{server}:{previous}", gtid=gtid, committed_us=committed_us, rows=rows))
                previous += 1
        cursor = manifest["endAt"]
        if cursor["gtidExecuted"] != f"{server}:1-{previous}":
            raise ValueError("Decoded GTIDs differ from archive metadata")
    return results


def main():
    day, schema = os.environ["ARCHIVE_DATE"], os.environ["SCHEMA"]
    rows = scan(Path("/archive") / day, schema)
    if "SELECTED_DELETION" in os.environ:
        selected = json.loads(os.environ["SELECTED_DELETION"])
        if selected not in rows or selected["previous"] != os.environ["STOP_AFTER"]:
            raise ValueError("Deletion changed after selection. Scan again.")
        return
    for row in rows:
        print("DELETION", json.dumps(row))
    print("DELETIONS", len(rows), schema, day)


if __name__ == "__main__":
    main()
