"""Verify an authenticated maintenance archive in owned, networkless tmpfs containers.

No source service, named volume, persistent database, or plaintext host file is used.
"""

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from infrastructure.compose.scripts import ops_compose_maintenance_inline as inline
from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_links as links
from infrastructure.compose.scripts import ops_compose_maintenance_sections as sections
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream

DATABASE = "govbiz_ops_llmops"
MAX_META = 32 * 1024 * 1024
MAX_OUTPUT = 64 * 1024 * 1024
TIMEOUT = 180
IDENTITY = re.compile(r"^[a-f0-9]{64}$")
IMAGE = re.compile(r"^sha256:[a-f0-9]{64}$")
TABLE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
DIGEST = re.compile(r"^[a-f0-9]{64}$")


class RestoreError(ValueError):
    """Private data and subprocess output are withheld from diagnostics."""


def _kill(process):
    try:
        process.kill()
    except OSError:
        pass


def _run(args, *, data=None, env=None, limit=MAX_OUTPUT, timeout=TIMEOUT):
    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    except OSError:
        raise RestoreError("Cannot start isolated verification process") from None
    timer = threading.Timer(timeout, _kill, args=(process,))
    timer.daemon = True
    timer.start()
    try:
        if data is not None:
            process.stdin.write(data)
            process.stdin.close()
        result = process.stdout.read(limit + 1)
        if len(result) > limit:
            process.kill()
            raise RestoreError("Isolated verification output exceeds limit")
        if process.wait(timeout=5) != 0:
            raise RestoreError("Isolated verification process failed")
        return result
    except (OSError, subprocess.SubprocessError):
        raise RestoreError("Isolated verification process failed") from None
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()


def _image(value):
    if not isinstance(value, str) or not IMAGE.fullmatch(value):
        raise RestoreError("Use an explicit local immutable image ID")
    actual = _run(["docker", "image", "inspect", "--format", "{{.Id}}", value], limit=256)
    if actual.decode("ascii").strip() != value:
        raise RestoreError("Required local image does not match")
    return value


def _private_archive(archive, key_file, host_free_bytes):
    if os.name != "posix":
        raise RestoreError("Use a private WSL/Linux ext4 archive")
    archive = Path(archive)
    if archive.is_symlink() or key_file.is_symlink():
        raise RestoreError("Archive and key must not be symbolic links")
    parent = archive.parent.resolve(strict=True)
    info = parent.stat()
    if (
        info.st_uid != os.getuid()
        or not stat.S_ISDIR(info.st_mode)
        or stat.S_IMODE(info.st_mode) & 0o077
        or keys.mount_type(parent, Path("/proc/self/mountinfo").read_text()) != "ext4"
    ):
        raise RestoreError("Archive directory must be private WSL/Linux ext4")
    fd = os.open(parent / archive.name, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        actual_path = Path(f"/proc/self/fd/{source.fileno()}").resolve(strict=True)
        if keys.mount_type(actual_path, Path("/proc/self/mountinfo").read_text()) != "ext4":
            raise RestoreError("Archive must use a private WSL/Linux ext4 filesystem")
        record = os.fstat(source.fileno())
        key_record = key_file.stat()
        if (
            not stat.S_ISREG(record.st_mode)
            or record.st_uid != os.getuid()
            or stat.S_IMODE(record.st_mode) != 0o600
            or record.st_nlink != 1
            or (record.st_dev, record.st_ino) == (key_record.st_dev, key_record.st_ino)
        ):
            raise RestoreError("Archive must be a distinct owned private regular file")
        if not 0 < record.st_size <= stream.MAX_PLAIN + len(stream.MAGIC) + 64:
            raise RestoreError("Archive exceeds the supported size")
        required = record.st_size + 128 * 1024 * 1024
    if type(host_free_bytes) is not int or host_free_bytes < required:
        raise RestoreError("Insufficient host space for isolated verification")
    fs = os.statvfs(parent)
    if fs.f_bavail * fs.f_frsize < required:
        raise RestoreError("Insufficient archive filesystem space for staging")
    return parent / archive.name


def _metadata(value, mysql_image):
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int:
        raise RestoreError("Invalid maintenance metadata")
    if value["schema_version"] != 1 or set(value) != {
        "schema_version",
        "database",
        "stores",
        "links",
    }:
        raise RestoreError("Unsupported maintenance metadata")
    db = value["database"]
    if (
        not isinstance(db, dict)
        or set(db) != {"name", "image", "version", "dump_sha256", "table_counts"}
        or db["name"] != DATABASE
        or db["image"] != mysql_image
        or not isinstance(db["version"], str)
        or not re.fullmatch(r"8\.4\.[0-9]+(?:[-.][A-Za-z0-9.-]+)?", db["version"])
        or not isinstance(db["dump_sha256"], str)
        or not DIGEST.fullmatch(db["dump_sha256"])
        or not isinstance(db["table_counts"], dict)
        or len(db["table_counts"]) > 5000
    ):
        raise RestoreError("Unsupported database metadata")
    for name, count in db["table_counts"].items():
        if (
            not isinstance(name, str)
            or not TABLE.fullmatch(name)
            or type(count) is not int
            or count < 0
        ):
            raise RestoreError("Invalid table inventory")
    stores = value["stores"]
    if not isinstance(stores, dict) or set(stores) != {
        "results",
        "evidence",
        "prefect",
    }:
        raise RestoreError("Invalid store metadata")
    for item in stores.values():
        if (
            not isinstance(item, dict)
            or set(item) != {"stream_sha256", "stream_bytes"}
            or not isinstance(item["stream_sha256"], str)
            or not DIGEST.fullmatch(item["stream_sha256"])
            or type(item["stream_bytes"]) is not int
            or not 0 <= item["stream_bytes"] <= sections.MAX_BYTES
        ):
            raise RestoreError("Invalid store metadata")
    if not isinstance(value["links"], dict):
        raise RestoreError("Invalid link evidence")
    return value


class _Reader:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.pending = b""

    def read(self, size):
        if size < 0 or size > sections.CHUNK:
            raise RestoreError("Invalid section read")
        while len(self.pending) < size:
            try:
                part = next(self.chunks)
            except StopIteration:
                break
            self.pending += part
        result, self.pending = self.pending[:size], self.pending[size:]
        return result


def _helper_script():
    volume = (
        Path(__file__).with_name("ops_compose_maintenance_volume.py").read_text(encoding="utf-8")
    )
    link_code = (
        Path(__file__).with_name("ops_compose_maintenance_links.py").read_text(encoding="utf-8")
    )
    return (
        "import base64, hashlib, json, pathlib, re, sys\n"
        "vol={'__name__':'volume_helper'}\nexec(" + repr(volume) + ",vol)\n"
        "lnk={'__name__':'links_helper'}\nexec(" + repr(link_code) + ",lnk)\n"
        "root=pathlib.Path('/restore')\n"
        "vol['assert_tmpfs'](root)\n"
        "summary=vol['restore'](root,sys.stdin.buffer)\n"
        "kind=sys.argv[1]\n"
        "if kind=='prefect': summary['prefect']=lnk['prefect_metadata'](root)\n"
        "if kind=='results':\n"
        " result={}\n total=0\n"
        " names={'request.json','capture/capture.json','reference-capture.json',"
        "'evaluation/comparison.json','evaluation/evidently.json','evaluation/manifest.json',"
        "'evaluation/report.html','evaluation/results.json'}\n"
        " for name,row in vol['inventory'](root).items():\n"
        "  if row['kind']=='file' and re.fullmatch(r'vector-cache/[a-f0-9]{64}\\.json',name):\n"
        "   digest=hashlib.sha256()\n"
        "   size=0\n"
        "   with (root/name).open('rb') as item:\n"
        "    while True:\n"
        "     chunk=item.read(65536)\n"
        "     if not chunk: break\n"
        "     digest.update(chunk)\n"
        "     size+=len(chunk)\n"
        "   if size!=row['size']: raise ValueError('vector cache size changed')\n"
        "   result[name]={'kind':'file','size':size,'sha256':digest.hexdigest(),"
        "'stream_verified':True}\n"
        "   continue\n"
        "  parts=name.split('/',1)\n"
        "  if row['kind']!='file' or len(parts)!=2 or parts[1] not in names: continue\n"
        "  if not re.fullmatch('[a-f0-9-]{36}',parts[0]): continue\n"
        "  if parts[1]=='evaluation/report.html':\n"
        "   digest=hashlib.sha256()\n"
        "   size=0\n"
        "   with (root/name).open('rb') as item:\n"
        "    while True:\n"
        "     chunk=item.read(65536)\n"
        "     if not chunk: break\n"
        "     digest.update(chunk)\n"
        "     size+=len(chunk)\n"
        "   if size!=row['size']: raise ValueError('result size changed')\n"
        "   result[name]={'kind':'file','size':size,'sha256':digest.hexdigest(),"
        "'stream_verified':True}\n"
        "   continue\n"
        "  total+=row['size']\n"
        "  if total>32*1024*1024 or row['size']>8*1024*1024: "
        "raise ValueError('result evidence limit')\n"
        "  data=(root/name).read_bytes()\n"
        "  result[name]={'kind':'file','size':len(data),'sha256':hashlib.sha256(data).hexdigest(),"
        "'data':base64.b64encode(data).decode()}\n"
        " summary['results']=result\n"
        "print(json.dumps(summary,sort_keys=True))\n"
    )


class _Targets:
    def __init__(self, mysql_image, helper_image):
        self.mysql_image = mysql_image
        self.helper_image = helper_image
        self.owned = []
        self.mysql = None
        self.active = None
        self.active_timer = None
        self.env = dict(os.environ)
        self.env["MYSQL_ROOT_PASSWORD"] = secrets.token_hex(32)
        if self.env.get("WSL_DISTRO_NAME"):
            # The Docker CLI may be docker.exe. Pass only this synthetic password
            # from WSL to Windows without exposing it in argv or diagnostics.
            prior = [entry for entry in self.env.get("WSLENV", "").split(":") if entry]
            prior = [entry for entry in prior if entry.split("/", 1)[0] != "MYSQL_ROOT_PASSWORD"]
            self.env["WSLENV"] = ":".join([*prior, "MYSQL_ROOT_PASSWORD/w"])

    def create(self, args):
        name = "govbiz-maint-" + uuid4().hex
        try:
            output = _run(
                [
                    "docker",
                    "create",
                    "--name",
                    name,
                    "--label",
                    "ai.govbiz.maintenance-disposable=" + name,
                    "--log-driver=none",
                    "--pull=never",
                    *args,
                ],
                env=self.env,
                limit=256,
            )
            identity = output.decode("ascii").strip()
            if not IDENTITY.fullmatch(identity):
                raise RestoreError("Invalid temporary container identity")
        except BaseException:
            # Docker may create a container just before its CLI is interrupted.
            # Remove it only after matching our unguessable ownership label.
            try:
                raw = (
                    _run(
                        [
                            "docker",
                            "inspect",
                            "--format",
                            '{{.Id}} {{index .Config.Labels "ai.govbiz.maintenance-disposable"}}',
                            name,
                        ],
                        limit=256,
                        timeout=15,
                    )
                    .decode("ascii")
                    .strip()
                    .split()
                )
                if len(raw) != 2 or not IDENTITY.fullmatch(raw[0]) or raw[1] != name:
                    raise RestoreError("Cannot confirm temporary container ownership")
                _run(
                    ["docker", "rm", "--force", "--volumes", raw[0]],
                    limit=256,
                    timeout=60,
                )
            except (RestoreError, UnicodeDecodeError):
                raise RestoreError("Cannot confirm temporary container cleanup") from None
            raise
        self.owned.append(identity)
        return identity

    def query(self, sql):
        if self.mysql is None:
            raise RestoreError("Temporary database is unavailable")
        command = [
            "docker",
            "exec",
            "-i",
            self.mysql,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=TCP --host=127.0.0.1 '
            "--user=root --default-character-set=utf8mb4 --batch --raw "
            "--skip-column-names --local-infile=0 " + DATABASE,
        ]
        return _run(command, data=sql.encode(), limit=MAX_OUTPUT).decode("utf-8").strip()

    def dump_digest(self):
        args = [
            "docker",
            "exec",
            self.mysql,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec "$@"',
            "sh",
            "mysqldump",
            "-u",
            "root",
            "--default-character-set=utf8mb4",
            "--single-transaction",
            "--no-tablespaces",
            "--set-gtid-purged=OFF",
            "--hex-blob",
            "--order-by-primary",
            "--skip-comments",
            "--skip-dump-date",
            "--skip-extended-insert",
            "--routines",
            "--events",
            "--triggers",
            DATABASE,
        ]
        try:
            process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            raise RestoreError("Cannot start temporary database comparison") from None
        timer = threading.Timer(TIMEOUT, _kill, args=(process,))
        timer.daemon = True
        timer.start()
        digest = hashlib.sha256()
        size = 0
        try:
            while True:
                data = process.stdout.read(stream.CHUNK)
                if not data:
                    break
                size += len(data)
                if size > 128 * 1024 * 1024:
                    raise RestoreError("Temporary database comparison exceeds limit")
                digest.update(data)
            if not size or process.wait(timeout=5) != 0:
                raise RestoreError("Temporary database comparison failed")
            return digest.hexdigest()
        except (OSError, subprocess.SubprocessError):
            raise RestoreError("Temporary database comparison failed") from None
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()

    def start_mysql(self, expected_version):
        self.mysql = self.create(
            [
                "--network=none",
                "--memory=768m",
                "--pids-limit=128",
                "--read-only",
                "--tmpfs=/var/lib/mysql:rw,nosuid,size=512m",
                "--tmpfs=/var/run/mysqld:rw,nosuid,size=8m",
                "--tmpfs=/tmp:rw,nosuid,size=16m",
                "--env",
                "MYSQL_ROOT_PASSWORD",
                "--env",
                "MYSQL_DATABASE=" + DATABASE,
                self.mysql_image,
                "--event-scheduler=OFF",
                "--mysqlx=0",
                "--performance-schema=OFF",
                "--innodb-buffer-pool-size=64M",
                "--skip-log-bin",
                "--local-infile=OFF",
            ]
        )
        _run(["docker", "start", self.mysql], limit=256)
        deadline = time.monotonic() + 90
        while True:
            try:
                actual = self.query("SELECT VERSION();")
                break
            except RestoreError:
                if time.monotonic() >= deadline:
                    raise RestoreError("Temporary database did not start") from None
                time.sleep(1)
        if actual != expected_version:
            raise RestoreError("Temporary MySQL version differs")

    def open_section(self, name):
        if self.active is not None:
            raise RestoreError("Another section is active")
        if name == "mysql":
            args = [
                "docker",
                "exec",
                "-i",
                self.mysql,
                "sh",
                "-c",
                'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=TCP --host=127.0.0.1 '
                "--user=root --default-character-set=utf8mb4 --binary-mode "
                "--local-infile=0 " + DATABASE,
            ]
        else:
            identity = self.create(
                [
                    "--interactive",
                    "--network=none",
                    "--read-only",
                    "--memory=512m",
                    "--pids-limit=32",
                    "--user=0:0",
                    "--cap-drop=ALL",
                    "--cap-add=CHOWN",
                    "--cap-add=DAC_OVERRIDE",
                    "--security-opt=no-new-privileges:true",
                    "--tmpfs=/restore:rw,noexec,nosuid,size=256m",
                    "--entrypoint",
                    "python",
                    self.helper_image,
                    "-B",
                    "-c",
                    inline.pack_script(_helper_script()),
                    name,
                ]
            )
            args = ["docker", "start", "--attach", "--interactive", identity]
        try:
            self.active = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            raise RestoreError("Cannot start isolated restore") from None
        self.active_timer = threading.Timer(TIMEOUT, _kill, args=(self.active,))
        self.active_timer.daemon = True
        self.active_timer.start()

    def write(self, data):
        try:
            self.active.stdin.write(data)
        except OSError:
            raise RestoreError("Temporary restore failed") from None

    def finish_section(self, name):
        process = self.active
        try:
            process.stdin.close()
            output = process.stdout.read(MAX_OUTPUT + 1)
            if len(output) > MAX_OUTPUT:
                process.kill()
                raise RestoreError("Temporary restore output exceeds limit")
            if process.wait(timeout=5) != 0:
                raise RestoreError("Temporary restore failed")
            if name == "mysql":
                return {}
            value = json.loads(output)
            if not isinstance(value, dict):
                raise RestoreError("Invalid temporary restore result")
            return value
        except (OSError, subprocess.SubprocessError, ValueError):
            raise RestoreError("Temporary restore failed") from None
        finally:
            self.active_timer.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            self.active = None
            self.active_timer = None

    def cleanup(self):
        if self.active is not None:
            if self.active_timer:
                self.active_timer.cancel()
            try:
                if self.active.poll() is None:
                    self.active.kill()
                    self.active.wait()
            except (OSError, subprocess.SubprocessError):
                pass
            for handle in (self.active.stdin, self.active.stdout):
                if handle and not handle.closed:
                    try:
                        handle.close()
                    except OSError:
                        pass
            self.active = None
        failed = False
        for identity in reversed(self.owned):
            try:
                _run(
                    ["docker", "rm", "--force", "--volumes", identity],
                    limit=256,
                    timeout=60,
                )
            except RestoreError:
                failed = True
        self.owned.clear()
        if failed:
            raise RestoreError("Could not remove an owned temporary container")


def _html_evidence(results):
    """Extract hashes from verified restored bytes without returning report contents."""
    evidence = {}
    for name, entry in results.items():
        if not isinstance(name, str) or not name.endswith("/evaluation/report.html"):
            continue
        parts = name.split("/")
        if len(parts) != 3 or parts[1:] != ["evaluation", "report.html"]:
            raise RestoreError("Invalid restored report path")
        try:
            if str(UUID(parts[0])) != parts[0]:
                raise ValueError
        except (ValueError, AttributeError):
            raise RestoreError("Invalid restored report identity") from None
        if (
            not isinstance(entry, dict)
            or set(entry) != {"kind", "size", "sha256", "stream_verified"}
            or entry["kind"] != "file"
            or entry["stream_verified"] is not True
            or type(entry["size"]) is not int
            or not 0 <= entry["size"] <= 8 * 1024 * 1024
            or not isinstance(entry["sha256"], str)
            or not DIGEST.fullmatch(entry["sha256"])
        ):
            raise RestoreError("Invalid restored report evidence")
        evidence[name] = dict(entry)
    return evidence


def _vector_cache_evidence(results):
    """Return hashes only for restored, strictly named evaluation-vector files."""
    evidence = {}
    for name, entry in results.items():
        if not isinstance(name, str) or not name.startswith("vector-cache/"):
            continue
        if not re.fullmatch(r"vector-cache/[a-f0-9]{64}\.json", name):
            raise RestoreError("Invalid restored vector cache path")
        if (
            not isinstance(entry, dict)
            or set(entry) != {"kind", "size", "sha256", "stream_verified"}
            or entry["kind"] != "file"
            or entry["stream_verified"] is not True
            or type(entry["size"]) is not int
            or not 0 < entry["size"] <= 32 * 1024 * 1024
            or not isinstance(entry["sha256"], str)
            or not DIGEST.fullmatch(entry["sha256"])
        ):
            raise RestoreError("Invalid restored vector cache evidence")
        evidence[name] = dict(entry)
    return evidence


def verify_archive(
    archive,
    key,
    mysql_image,
    helper_image,
    *,
    include_html_evidence=False,
    include_vector_cache_evidence=False,
):
    """Authenticate first; restore and compare only in owned temporary containers."""
    mysql_image, helper_image = _image(mysql_image), _image(helper_image)
    targets = _Targets(mysql_image, helper_image)
    metadata_bytes = bytearray()
    state = {
        "metadata": None,
        "results": None,
        "prefect": None,
        "stage": "AUTHENTICATION",
    }
    try:
        with closing(stream.open_stream(archive, key, stream.MAX_PLAIN)) as chunks:

            def consume(name, data):
                state["stage"] = name.upper()
                if name == "metadata":
                    if data is not None:
                        metadata_bytes.extend(data)
                        if len(metadata_bytes) > MAX_META:
                            raise RestoreError("Metadata exceeds size limit")
                    else:
                        state["metadata"] = _metadata(json.loads(metadata_bytes), mysql_image)
                        state["stage"] = "DATABASE_START"
                        targets.start_mysql(state["metadata"]["database"]["version"])
                    return
                if state["metadata"] is None:
                    raise RestoreError("Metadata is missing")
                if targets.active is None:
                    targets.open_section(name)
                if data is not None:
                    targets.write(data)
                else:
                    result = targets.finish_section(name)
                    if name == "results":
                        state["results"] = result.get("results")
                    elif name == "prefect":
                        state["prefect"] = result.get("prefect")

            summary = sections.unpack_sections(_Reader(chunks), consume)
        state["stage"] = "SECTION_DIGEST"
        metadata = state["metadata"]
        if summary["mysql"]["sha256"] != metadata["database"]["dump_sha256"]:
            raise RestoreError("Database dump digest differs")
        for name in ("results", "evidence", "prefect"):
            if summary[name] != {
                "bytes": metadata["stores"][name]["stream_bytes"],
                "sha256": metadata["stores"][name]["stream_sha256"],
            }:
                raise RestoreError("Store stream digest differs")
        state["stage"] = "DATABASE_COUNTS"
        actual_tables = set(
            targets.query(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema=DATABASE() AND table_type='BASE TABLE';"
            ).splitlines()
        )
        counts = metadata["database"]["table_counts"]
        if actual_tables != set(counts):
            raise RestoreError("Restored table inventory differs")
        for name, expected in counts.items():
            if targets.query("SELECT COUNT(*) FROM `" + name + "`;") != str(expected):
                raise RestoreError("Restored table count differs")
        state["stage"] = "DATABASE_CONTENT"
        if targets.dump_digest() != metadata["database"]["dump_sha256"]:
            raise RestoreError("Restored database content differs")
        if not isinstance(state["results"], dict) or not isinstance(state["prefect"], dict):
            raise RestoreError("Incomplete restored store verification")
        state["stage"] = "LINKS"
        restored = links.capture_links(
            targets.query,
            state["prefect"],
            state["results"],
            shared_copy=links.verified_shared_copy,
        )
        result = {
            "status": "VERIFIED",
            **links.compare_links(metadata["links"], restored),
        }
        if include_html_evidence:
            result["html_evidence"] = _html_evidence(state["results"])
        if include_vector_cache_evidence:
            result["vector_cache_evidence"] = _vector_cache_evidence(state["results"])
        return result
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, OSError):
        raise RestoreError("Maintenance archive verification failed at " + state["stage"]) from None
    finally:
        targets.cleanup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--mysql-image", required=True)
    parser.add_argument("--helper-image", required=True)
    parser.add_argument("--host-free-bytes", required=True, type=int)
    args = parser.parse_args()
    try:
        key = keys.read_private_key(args.key_file)
        path = _private_archive(args.archive, args.key_file, args.host_free_bytes)
        print(
            json.dumps(
                verify_archive(path, key, args.mysql_image, args.helper_image),
                sort_keys=True,
            )
        )
    except (OSError, ValueError):
        parser.exit(1, "Isolated archive verification failed; private details withheld.\n")


if __name__ == "__main__":
    main()
