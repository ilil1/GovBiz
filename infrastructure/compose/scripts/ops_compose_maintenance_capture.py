"""Read-only Compose source streams for an encrypted maintenance backup.

No plaintext file is created. The caller must suspend writers and prove that the
admission gate is closed before calling these functions.
"""

import base64
import hashlib
import json
import os
import re
import select
import signal
import stat
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_links as links
from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume
from infrastructure.backup.scripts import ops_db_snapshot as database

storage = database.storage
HELPER = Path(volume.__file__).read_text(encoding="utf-8")
CHUNK = 64 * 1024
MAX_SELECTED = 32 * 1024 * 1024
TIMEOUT = 180
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
KEEP = re.compile(
    r"^" + UUID + r"/(?:request\.json|reference-capture\.json|"
    r"capture/capture\.json|evaluation/(?:manifest|comparison|results|evidently)\.json|"
    r"evaluation/report\.html)$"
)


def host_c_free_bytes():
    """Read actual Windows C: available bytes through its verified WSL mount."""
    from infrastructure.compose.scripts import ops_compose_maintenance_key as keys

    mount = Path("/mnt/c")
    filesystem = keys.mount_type(mount, Path("/proc/self/mountinfo").read_text())
    if filesystem not in {"9p", "drvfs"}:
        raise ValueError("Windows C: is not mounted through verified DrvFs")
    info = os.statvfs(mount)
    return info.f_bavail * info.f_frsize


def container_stream(image, owner, action):
    """Stream one fixed mount through a networkless read-only helper container."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image) or not re.fullmatch(r"[a-f0-9]{64}", owner):
        raise ValueError("A pinned source image and container are required")
    if action not in {"capture-results", "capture-evidence", "capture-prefect"}:
        raise ValueError("Unsupported source volume")
    marker = uuid4().hex
    args = [
        "docker",
        "create",
        "--pull=never",
        "--network=none",
        "--log-driver=none",
        "--read-only",
        "--label=ai.govbiz.maintenance-source=" + marker,
        "--user=0:0",
        "--security-opt=no-new-privileges:true",
        "--volumes-from",
        owner + ":ro",
        "--entrypoint",
        "python",
        image,
        "-B",
        "-c",
        HELPER,
        action,
    ]
    identity = storage.run(args).decode().strip()
    if not re.fullmatch(r"[a-f0-9]{64}", identity):
        raise ValueError("Invalid disposable source helper identity")
    process = None
    try:
        process = subprocess.Popen(
            ["docker", "start", "--attach", identity],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                raise ValueError("Source volume read timed out")
            chunk = process.stdout.read1(CHUNK)
            if not chunk:
                break
            yield chunk
        exit_code = process.wait(timeout=max(1, deadline - time.monotonic()))
        if exit_code != 0:
            raise ValueError(f"Source {action} volume capture failed (exit {exit_code})")
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            process.stdout.close()
        item = storage.inspect(identity)
        labels = item["Config"].get("Labels") or {}
        if item["Id"] != identity or labels.get("ai.govbiz.maintenance-source") != marker:
            raise ValueError("Disposable helper ownership changed")
        storage.run(["docker", "rm", "--force", identity])


def inspect_stream(chunks, *, extract=False):
    """Hash a source stream and keep only small files needed for link verification."""
    digest = hashlib.sha256()
    total = 0
    pending = bytearray()
    current = None
    captured = bytearray()
    file_digest = None
    size = 0
    entries = {}
    seen_end = False
    count = 0
    source_bytes = 0
    selected_bytes = 0
    for chunk in chunks:
        if not isinstance(chunk, bytes) or not 0 < len(chunk) <= CHUNK:
            raise ValueError("Invalid source stream chunk")
        digest.update(chunk)
        total += len(chunk)
        if total > 384 * 1024 * 1024:
            raise ValueError("Source stream exceeds size limit")
        pending.extend(chunk)
        while b"\n" in pending:
            raw, _, rest = pending.partition(b"\n")
            pending = bytearray(rest)
            if not raw or len(raw) > volume.MAX_LINE or seen_end:
                raise ValueError("Invalid source stream record")
            record = json.loads(raw)
            if "entry" in record:
                if current is not None:
                    raise ValueError("Unterminated source file")
                count += 1
                if count > volume.MAX_ENTRIES:
                    raise ValueError("Source stream entry limit exceeded")
                if record.get("kind") == "file":
                    if type(record.get("size")) is not int or record["size"] < 0:
                        raise ValueError("Invalid source file size")
                    source_bytes += record["size"]
                    current = record
                    file_digest = hashlib.sha256()
                    captured = bytearray()
                    size = 0
            elif set(record) == {"chunk"} and current is not None:
                data = base64.b64decode(record["chunk"], validate=True)
                if not data or len(data) > volume.CHUNK:
                    raise ValueError("Invalid source file chunk")
                size += len(data)
                file_digest.update(data)
                if (
                    extract
                    and KEEP.fullmatch(current["entry"])
                    and not current["entry"].endswith("/evaluation/report.html")
                ):
                    if size > 8 * 1024 * 1024:
                        raise ValueError("Required source artifact exceeds size limit")
                    selected_bytes += len(data)
                    if selected_bytes > MAX_SELECTED:
                        raise ValueError("Selected source evidence exceeds memory limit")
                    captured.extend(data)
            elif set(record) == {"sha256"} and current is not None:
                if size != current["size"] or file_digest.hexdigest() != record["sha256"]:
                    raise ValueError("Source file content changed")
                if extract and KEEP.fullmatch(current["entry"]):
                    if size > 8 * 1024 * 1024:
                        raise ValueError("Required source artifact exceeds size limit")
                    entry = {"kind": "file", "size": size, "sha256": record["sha256"]}
                    if current["entry"].endswith("/evaluation/report.html"):
                        # Hash every source byte but never retain legacy HTML in memory.
                        entry["stream_verified"] = True
                    else:
                        entry["data"] = base64.b64encode(captured).decode("ascii")
                    entries[current["entry"]] = entry
                current = None
            elif set(record) == {"end"} and current is None:
                if record["end"] != count:
                    raise ValueError("Source volume inventory differs")
                seen_end = True
            else:
                raise ValueError("Unsupported source stream record")
        if len(pending) > volume.MAX_LINE:
            raise ValueError("Oversized source stream line")
    if pending or current is not None or not seen_end:
        raise ValueError("Incomplete source volume stream")
    return {
        "stream_sha256": digest.hexdigest(),
        "stream_bytes": total,
        "source_bytes": source_bytes,
        "entries": count,
    }, entries


def mysql_query(identity, database_name):
    if not re.fullmatch(r"[a-f0-9]{64}", identity) or database_name != "govbiz_ops_llmops":
        raise ValueError("Unexpected source database identity")
    return lambda sql: storage.sql(identity, database_name, sql).decode("utf-8").strip()


def mysql_dump(identity, database_name, *, retain):
    """Bound dump stdout while reading; never write plaintext to disk."""
    if not re.fullmatch(r"[a-f0-9]{64}", identity) or database_name != "govbiz_ops_llmops":
        raise ValueError("Unexpected source database identity")
    process = subprocess.Popen(
        ["docker", "exec", identity, *storage.AUTH, *storage.DUMP, database_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    digest = hashlib.sha256()
    kept = bytearray() if retain else None
    size = 0
    deadline = time.monotonic() + TIMEOUT
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                raise ValueError("Source database dump timed out")
            chunk = process.stdout.read1(CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > 128 * 1024 * 1024:
                raise ValueError("Source database dump exceeds size limit")
            digest.update(chunk)
            if kept is not None:
                kept.extend(chunk)
        if process.wait(timeout=max(1, deadline - time.monotonic())) != 0 or not size:
            raise ValueError("Source database dump failed")
        return digest.hexdigest(), bytes(kept) if kept is not None else None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        process.stdout.close()


def mysql_snapshot(identity, image, database_name, *, retain=True):
    """Read a bounded MySQL dump and table counts without writing plaintext files."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Source MySQL image must be immutable")
    query = mysql_query(identity, database_name)
    version = query("SELECT VERSION();")
    if not re.fullmatch(r"8\.4\.\d+", version):
        raise ValueError("Source MySQL version is unsupported")
    names = query(database.TABLES).splitlines()
    if (
        not database.REQUIRED_TABLES.issubset(names)
        or len(names) != len(set(names))
        or any(not re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in names)
    ):
        raise ValueError("Invalid source database inventory")
    raw_counts = query("\n".join(f"SELECT '{name}', COUNT(*) FROM `{name}`;" for name in names))
    counts = {}
    for row in raw_counts.splitlines():
        name, value = row.split("\t")
        if name in counts or not value.isdecimal():
            raise ValueError("Invalid source database count")
        counts[name] = int(value)
    if set(counts) != set(names):
        raise ValueError("Incomplete source database counts")
    digest, dump = mysql_dump(identity, database_name, retain=retain)
    return {
        "name": database_name,
        "image": image,
        "version": version,
        "dump_sha256": digest,
        "table_counts": counts,
    }, dump


def prefect_snapshot(image, owner, *, require_no_schedules=False):
    """Inspect SQLite only after copying its full WAL-bearing source into tmpfs."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image) or not re.fullmatch(r"[a-f0-9]{64}", owner):
        raise ValueError("A pinned Prefect image and container are required")
    if require_no_schedules:
        owner_state = storage.inspect(owner)
        if owner_state["Id"] != owner or owner_state["State"]["Running"]:
            raise ValueError("Prefect must remain stopped for schedule verification")
    link_code = Path(links.__file__).read_text(encoding="utf-8")
    code = (
        "import sys,types,io,json\n"
        "v=types.ModuleType('volume');exec(" + repr(HELPER) + ",v.__dict__)\n"
        "l=types.ModuleType('links');exec(" + repr(link_code) + ",l.__dict__)\n"
        "v.assert_tmpfs('/restore')\n"
        "data=io.BytesIO();v.capture('/var/lib/prefect',data);data.seek(0)\n"
        "v.restore('/restore',data)\n"
        "flows=(l.prefect_quiescent('/restore') if sys.argv[1]=='guard' "
        "else l.prefect_metadata('/restore'))\n"
        "print(json.dumps(flows,sort_keys=True))\n"
    )
    from infrastructure.compose.scripts.ops_compose_maintenance_inline import pack_script

    code = pack_script(code)
    args = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--log-driver=none",
        "--read-only",
        "--user=0:0",
        "--security-opt=no-new-privileges:true",
        "--volumes-from",
        owner + ":ro",
        "--tmpfs=/restore:rw,nosuid,nodev,size=256m",
        "--entrypoint",
        "python",
        image,
        "-B",
        "-c",
        code,
        "guard" if require_no_schedules else "snapshot",
    ]
    result = json.loads(storage.run(args, timeout=TIMEOUT))
    if require_no_schedules:
        owner_state = storage.inspect(owner)
        if owner_state["Id"] != owner or owner_state["State"]["Running"]:
            raise ValueError("Prefect restarted during schedule verification")
    return result


def _chunks(value):
    for index in range(0, len(value), CHUNK):
        yield value[index : index + CHUNK]


def _repeat_stream(image, owner, action, expected):
    digest = hashlib.sha256()
    size = 0
    source = container_stream(image, owner, action)
    try:
        for chunk in source:
            digest.update(chunk)
            size += len(chunk)
            yield chunk
    finally:
        source.close()
    if digest.hexdigest() != expected["stream_sha256"] or size != expected["stream_bytes"]:
        raise ValueError("Source volume changed between scans")


@contextmanager
def maintenance_deadline(window_minutes):
    """Leave three minutes for cleanup before the next permitted slot."""
    if (
        os.name != "posix"
        or threading.current_thread() is not threading.main_thread()
        or type(window_minutes) is not int
        or not 5 <= window_minutes <= 120
    ):
        raise ValueError("Maintenance requires a bounded POSIX main-thread window")
    previous = signal.getsignal(signal.SIGUSR1)
    if previous != signal.SIG_DFL:
        raise ValueError("Maintenance deadline signal is already in use")

    def expired(_signum, _frame):
        raise TimeoutError("Maintenance time limit reached")

    signal.signal(signal.SIGUSR1, expired)
    timer = threading.Timer((window_minutes - 3) * 60, lambda: os.kill(os.getpid(), signal.SIGUSR1))
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
        signal.signal(signal.SIGUSR1, previous)


def create_snapshot(
    *,
    project,
    identities,
    results_volume,
    prefect_volume,
    output,
    key_file,
    host_free_bytes,
    stop_writers=False,
    window_minutes=30,
    defer_api_restore=False,
):
    """Capture an already-paused source; publish only after isolated restoration succeeds.

    ops-sync and admission must already be paused by the audited operational
    procedure. This function never changes admission or starts ops-sync.
    """
    from infrastructure.compose.scripts.ops_compose_maintenance_operation import SYNC_RECOVERY_VERIFIED

    if not SYNC_RECOVERY_VERIFIED:
        raise ValueError("Maintenance capture is disabled until scheduler recovery is verified")
    from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
    from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
    from infrastructure.compose.scripts import ops_compose_maintenance_sections as sections
    from infrastructure.compose.scripts import ops_compose_maintenance_space as space
    from infrastructure.compose.scripts import ops_compose_maintenance_stream as encrypted

    # Import late: a missing or unvalidated restore implementation fails before any stop.
    from infrastructure.compose.scripts.ops_compose_maintenance_restore import verify_archive

    key = keys.read_private_key(key_file)
    output = Path(output)
    if not stop_writers:
        raise ValueError("Snapshot requires the explicit stop option")
    source = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    environment = dict(
        item.split("=", 1) for item in source["ops-service"]["Config"].get("Env", [])
    )
    if (
        environment.get("DB_HOST") != "ops-mysql"
        or environment.get("DB_NAME") != "govbiz_ops_llmops"
    ):
        raise ValueError("Unexpected source database")
    query = mysql_query(identities["ops-mysql"], "govbiz_ops_llmops")
    directory = output.parent.resolve(strict=True)
    stage_dir = directory / (".govbiz-verified-" + uuid4().hex)
    staged = stage_dir / "snapshot.enc"
    stage_identity = None
    try:
        with (
            maintenance_deadline(window_minutes),
            quiet.suspend_writers(
                project,
                identities,
                results_volume,
                prefect_volume,
                query,
                stop_writers=True,
                window_minutes=window_minutes,
                defer_api_restore=defer_api_restore,
            ) as frozen,
        ):
            database_info, dump = mysql_snapshot(
                identities["ops-mysql"], frozen["ops-mysql"]["Image"], "govbiz_ops_llmops"
            )
            descriptors = {
                "results": (
                    frozen["evaluation-runner"]["Image"],
                    identities["evaluation-runner"],
                    "capture-results",
                ),
                "evidence": (
                    frozen["ops-service"]["Image"],
                    identities["ops-service"],
                    "capture-evidence",
                ),
                "prefect": (frozen["prefect"]["Image"], identities["prefect"], "capture-prefect"),
            }
            stores = {}
            selected = None
            for kind, (image, owner, action) in descriptors.items():
                source_stream = container_stream(image, owner, action)
                try:
                    stores[kind], evidence = inspect_stream(
                        source_stream, extract=kind == "results"
                    )
                finally:
                    source_stream.close()
                if kind == "results":
                    selected = evidence
            prefect = prefect_snapshot(
                frozen["prefect"]["Image"], identities["prefect"], require_no_schedules=True
            )
            baseline = links.capture_links(
                query, prefect, selected, shared_copy=links.verified_shared_copy
            )
            metadata = json.dumps(
                {
                    "schema_version": 1,
                    "database": database_info,
                    "stores": {
                        name: {
                            "stream_sha256": item["stream_sha256"],
                            "stream_bytes": item["stream_bytes"],
                        }
                        for name, item in stores.items()
                    },
                    "links": baseline,
                },
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            estimate = space.estimate(
                len(dump),
                {
                    name: {"bytes": info["source_bytes"], "entries": info["entries"]}
                    for name, info in stores.items()
                },
                metadata_bytes=len(metadata),
            )
            space.check_destination(
                directory,
                key_file,
                output,
                host_free_bytes=min(host_free_bytes, host_c_free_bytes()),
                required_free_bytes=estimate["required_free_bytes"],
            )
            # Record ownership atomically against catchable interruption. Only this
            # private directory and its expected ciphertext may ever be removed.
            mask = {signal.SIGINT, signal.SIGTERM, signal.SIGUSR1, signal.SIGALRM}
            old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, mask)
            try:
                os.mkdir(stage_dir, 0o700)
                info = stage_dir.lstat()
                stage_identity = (info.st_dev, info.st_ino)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
            streams = [
                _repeat_stream(*descriptors[name], stores[name])
                for name in ("results", "evidence", "prefect")
            ]
            framed = sections.pack_sections(
                [("metadata", _chunks(metadata)), ("mysql", _chunks(dump))]
                + list(zip(("results", "evidence", "prefect"), streams, strict=True))
            )

            def plaintext():
                try:
                    for frame in framed:
                        yield from _chunks(frame)
                finally:
                    framed.close()
                    for stream in streams:
                        stream.close()

            encrypted.seal_stream(plaintext(), key, staged, estimate["max_plain_bytes"])
            second_info, _ = mysql_snapshot(
                identities["ops-mysql"],
                frozen["ops-mysql"]["Image"],
                "govbiz_ops_llmops",
                retain=False,
            )
            if second_info != database_info:
                raise ValueError("Source database changed during capture")
            # Verifier must restore only disposable networkless MySQL and tmpfs.
            verified = verify_archive(
                staged, key, frozen["ops-mysql"]["Image"], frozen["prefect"]["Image"]
            )
            if not isinstance(verified, dict) or verified.get("status") != "VERIFIED":
                raise ValueError("Isolated snapshot restore verification failed")
        os.link(staged, output)
        return {"status": "VERIFIED", "verification": verified}
    finally:
        if stage_identity is not None:
            info = stage_dir.lstat()
            if (info.st_dev, info.st_ino) != stage_identity or not stat.S_ISDIR(info.st_mode):
                raise ValueError("Private staging directory identity changed")
            children = list(stage_dir.iterdir())
            if any(child.name != "snapshot.enc" for child in children):
                raise ValueError("Unexpected file in private staging directory")
            if children:
                item = staged.lstat()
                if not stat.S_ISREG(item.st_mode) or item.st_uid != os.getuid():
                    raise ValueError("Ciphertext staging ownership changed")
                staged.unlink()
            stage_dir.rmdir()
