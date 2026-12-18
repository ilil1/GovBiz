"""Real isolated MySQL and WAL coverage for maintenance link verification."""

import base64
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_links as links
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_maintenance_schedule as schedule
from infrastructure.compose.scripts import ops_compose_maintenance_sections as sections
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream
from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume
from infrastructure.backup.scripts import ops_state_links as state_links

IMAGE = os.environ.get("OPS_COMPOSE_MAINTENANCE_MYSQL_IMAGE")
HELPER = os.environ.get("OPS_COMPOSE_MAINTENANCE_HELPER_IMAGE")


def run(args, *, data=None, env=None, timeout=30):
    result = subprocess.run(args, input=data, capture_output=True, env=env, timeout=timeout)
    if result.returncode:
        error = result.stderr.lower()
        categories = (
            (b"wsl", "WSL transport"),
            (b"container is not running", "container stopped"),
            (b"no such container", "container absent"),
            (b"out of memory", "out of memory"),
            (b"unknown column", "schema column missing"),
            (b"doesn't exist", "schema object missing"),
            (b"access denied", "authentication"),
            (b"syntax", "SQL syntax"),
            (b"connect", "connection"),
        )
        reason = next((label for token, label in categories if token in error), "other")
        code = re.search(rb"error ([0-9]{4}) \([a-z0-9]{5}\)", error)
        if code is not None:
            reason += "; MySQL error " + code.group(1).decode("ascii")
        raise RuntimeError(
            f"Synthetic Docker/MySQL step failed: {reason}; exit={result.returncode}"
        )
    return result.stdout


def entry(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    return {
        "kind": "file",
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "data": base64.b64encode(raw).decode(),
    }


def quote(value):
    return "_utf8mb4 0x" + str(value).encode("utf-8").hex()


@unittest.skipUnless(IMAGE, "Explicit isolated MySQL image is required")
class MaintenanceRealMySQLTests(unittest.TestCase):
    def setUp(self):
        self.project = "synthetic" + uuid4().hex[:14]
        self.password = secrets.token_hex(32)
        self.containers = []
        self.env = {**os.environ, "MYSQL_ROOT_PASSWORD": self.password}
        self.ids = [str(uuid4()) for _ in range(6)]
        self.flows = [str(uuid4()) for _ in range(5)]
        self.deployment, self.schedule, self.occurrence = (str(uuid4()) for _ in range(3))
        self.temp = tempfile.TemporaryDirectory(
            prefix="govbiz-maintenance-synthetic-", dir="/dev/shm"
        )
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.remove_containers)
        self.source = self.start_mysql()
        # This case first verifies seed SQL on one server; delay the second
        # synthetic server until an actual restore is needed.
        self.target = (
            None
            if self._testMethodName == "test_real_mysql_shared_seed_database_copy_requires_all_evidence"
            else self.start_mysql()
        )

    def start_mysql(self):
        identity = (
            run(
                [
                    "docker",
                    "create",
                    "--pull=never",
                    "--network=none",
                    "--label",
                    "ai.govbiz.synthetic=" + self.project,
                    "--memory=512m",
                    "--pids-limit=128",
                    "--tmpfs=/var/lib/mysql:rw,nosuid,size=384m",
                    "--env",
                    "MYSQL_ROOT_PASSWORD",
                    "--env",
                    "MYSQL_DATABASE=govbiz_ops_llmops",
                    IMAGE,
                    "--mysqlx=0",
                    "--performance-schema=OFF",
                    "--innodb-buffer-pool-size=64M",
                    "--skip-log-bin",
                ],
                env=self.env,
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise RuntimeError("Invalid synthetic container identity")
        self.containers.append(identity)
        run(["docker", "start", identity])
        deadline = time.monotonic() + 90
        while True:
            try:
                self.query(identity, "SELECT VERSION()")
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)
        return identity

    def remove_containers(self):
        for identity in reversed(self.containers):
            if re.fullmatch(r"[a-f0-9]{64}", identity):
                subprocess.run(
                    ["docker", "rm", "--force", "--volumes", identity],
                    capture_output=True,
                    timeout=60,
                )

    def query(self, identity, sql):
        command = [
            "docker",
            "exec",
            "-i",
            identity,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=TCP --host=127.0.0.1 '
            "--user=root --default-character-set=utf8mb4 --batch --raw "
            "--skip-column-names govbiz_ops_llmops",
        ]
        return run(command, data=sql.encode("utf-8"), timeout=60).decode("utf-8")

    def dump_restore(self, transform=lambda sql: sql):
        command = [
            "docker",
            "exec",
            "-i",
            self.source,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump --protocol=TCP --host=127.0.0.1 '
            "--user=root --default-character-set=utf8mb4 --single-transaction "
            "--no-tablespaces --set-gtid-purged=OFF --hex-blob --order-by-primary "
            "--skip-comments --skip-dump-date --skip-extended-insert "
            "--routines --events --triggers govbiz_ops_llmops",
        ]
        sql = transform(run(command, timeout=90))
        command = [
            "docker",
            "exec",
            "-i",
            self.target,
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=TCP --host=127.0.0.1 '
            "--user=root --default-character-set=utf8mb4 govbiz_ops_llmops",
        ]
        run(command, data=sql, timeout=90)

    def schema_and_data(self):
        self.query(
            self.source,
            """
CREATE TABLE auth_user(id int primary key, username varchar(150), is_active boolean);
CREATE TABLE evaluations_evaluationrun(id char(32) primary key, status varchar(16),
 prefect_flow_run_id char(32),
 dataset_id varchar(100), execution_mode varchar(10), execution_spec_sha256 varchar(64),
 evaluation_run_id varchar(32), summary JSON, source_run_id char(32),
 execution_spec JSON, requested_by_id int, candidate_capture_id varchar(128),
 reference_capture_id varchar(128));
CREATE TABLE evaluations_evaluationschedule(id char(32) primary key, dataset_id varchar(100),
 active_dataset varchar(100), request JSON, max_usage JSON, daily_at time,
 starts_on date, ends_on date,
 paused_at datetime, requested_by_id int, paused_by_id int, pause_request_id char(32),
 reason varchar(500), pause_reason varchar(500));
CREATE TABLE evaluations_evaluationscheduleoccurrence(id char(32) primary key, schedule_id char(32),
 scheduled_on date, status varchar(10), reason_code varchar(64), run_id char(32));
CREATE TABLE evaluations_evaluationbudgetreservation(run_id char(32) primary key, budget_id int,
 max_calls int, max_input_tokens int, max_output_tokens int, reserved_input_tokens int,
 reserved_output_tokens int, worker_id char(32), closed_at datetime);
CREATE TABLE evaluations_evaluationartifactwriter(run_id char(32) primary key, flow_id char(32),
 spec_hash varchar(64), journal_synced boolean);
CREATE TABLE evaluations_evaluationlegacyreportverification(run_id char(32) primary key,
 manifest_sha256 varchar(64), report_sha256 varchar(64));
CREATE TABLE evaluations_evaluationartifact(run_id char(32), name varchar(255), sha256 varchar(64),
 byte_size bigint, content longblob, unique(run_id,name));
INSERT INTO auth_user VALUES(1,'합성 관리자',true);
""",
        )
        for index, identifier in enumerate(self.ids):
            complete = index < 5
            flow = quote(UUID(self.flows[index]).hex) if complete else "NULL"
            status = "COMPLETED" if complete else "FAILED"
            self.query(
                self.source,
                f"INSERT INTO evaluations_evaluationrun VALUES ({quote(UUID(identifier).hex)},"
                f"{quote(status)},{flow},'fixture','live',{quote('a' * 64)},{quote('b' * 32)},"
                f"JSON_OBJECT('completed', TRUE),NULL,JSON_OBJECT(),1,NULL,NULL)",
            )
        self.query(
            self.source,
            f"INSERT INTO evaluations_evaluationschedule VALUES ({quote(UUID(self.schedule).hex)},"
            "'fixture','fixture',JSON_OBJECT('model','synthetic'),JSON_OBJECT('calls',5),"
            "'09:30:00','2026-01-01','2026-01-31',NULL,1,NULL,NULL,'synthetic','')",
        )
        self.query(
            self.source,
            "INSERT INTO evaluations_evaluationscheduleoccurrence VALUES ("
            f"{quote(UUID(self.occurrence).hex)},"
            f"{quote(UUID(self.schedule).hex)},'2026-01-01','SUBMITTED','',{quote(UUID(self.ids[0]).hex)})",
        )
        self.query(
            self.source,
            "INSERT INTO evaluations_evaluationbudgetreservation VALUES ("
            f"{quote(UUID(self.ids[5]).hex)},"
            "1,5,32768,2000,163840,10000,NULL,NULL)",
        )
        self.query(
            self.source,
            "INSERT INTO evaluations_evaluationartifactwriter VALUES ("
            f"{quote(UUID(self.ids[0]).hex)},"
            f"{quote(UUID(self.flows[0]).hex)},{quote('a' * 64)},true)",
        )
        comparison = entry(
            {"schema_version": 2, "evaluation_run_id": "b" * 32, "current": {"completed": True}}
        )
        manifest = entry(
            {
                "status": "completed",
                "execution_spec_sha256": "a" * 64,
                "evaluation_run_id": "b" * 32,
                "report_format": "comparison-json-v1",
                "report": "comparison.json",
                "artifact_sha256": {"comparison.json": comparison["sha256"]},
            }
        )
        request = entry(
            {
                "request_id": self.ids[0],
                "prefect_flow_run_id": self.flows[0],
                "dataset_id": "fixture",
                "execution_mode": "live",
                "execution_spec_sha256": "a" * 64,
            }
        )
        result = {
            "request.json": request,
            "evaluation/manifest.json": manifest,
            "evaluation/comparison.json": comparison,
        }
        for name, value in result.items():
            self.query(
                self.source,
                "INSERT INTO evaluations_evaluationartifact VALUES ("
                f"{quote(UUID(self.ids[0]).hex)},"
                f"{quote(name)},{quote(value['sha256'])},{value['size']},FROM_BASE64({quote(value['data'])}))",
            )
        return {self.ids[0] + "/" + name: value for name, value in result.items()}

    def prefect_copies(self):
        root = Path(self.temp.name)
        original, restored = root / "prefect-source", root / "prefect-restored"
        original.mkdir()
        restored.mkdir()
        db = sqlite3.connect(original / "prefect.db")
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(
            "CREATE TABLE deployment(id TEXT); CREATE TABLE deployment_schedule(active INTEGER);"
            "CREATE TABLE flow_run(id TEXT, state_type TEXT, parameters TEXT, deployment_id TEXT);"
            "CREATE TABLE flow_run_state(flow_run_id TEXT, type TEXT);"
        )
        db.execute("INSERT INTO deployment VALUES(?)", (self.deployment,))
        db.execute("INSERT INTO deployment_schedule VALUES(1)")
        for identifier, flow in zip(self.ids[:5], self.flows, strict=True):
            db.execute(
                "INSERT INTO flow_run VALUES(?,?,?,?)",
                (flow, "COMPLETED", json.dumps({"request_id": identifier}), self.deployment),
            )
            db.execute("INSERT INTO flow_run_state VALUES(?,?)", (flow, "COMPLETED"))
        db.commit()
        self.assertTrue((original / "prefect.db-wal").is_file())
        return original, restored

    def archive_roundtrip(self, sql, original, restored, baseline):
        root = Path(self.temp.name)
        result = root / "results-source"
        evidence = root / "evidence-source"
        result.mkdir()
        evidence.mkdir()
        (result / "result.json").write_bytes(b"SYNTHETIC-RESULT-ONLY" + b"x" * 300000)
        html_id = "00000000-0000-0000-0000-000000000001"
        html = result / html_id / "evaluation" / "report.html"
        html.parent.mkdir(parents=True)
        html_bytes = b"<html>synthetic preserved report</html>"
        html.write_bytes(html_bytes)
        (evidence / "fixture.json").write_text("synthetic evidence", encoding="utf-8")
        payloads = {}
        for name, path in (("results", result), ("evidence", evidence), ("prefect", original)):
            sink = io.BytesIO()
            volume.capture(path, sink)
            payloads[name] = sink.getvalue()
        payloads["mysql"] = sql
        image_id = (
            run(["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"]).decode().strip()
        )
        tables = self.query(
            self.source,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=DATABASE() AND table_type='BASE TABLE'",
        ).splitlines()
        counts = {}
        for name in tables:
            self.assertRegex(name, r"^[a-z0-9_]+$")
            counts[name] = int(self.query(self.source, f"SELECT COUNT(*) FROM `{name}`").strip())
        metadata = {
            "schema_version": 1,
            "database": {
                "name": "govbiz_ops_llmops",
                "image": image_id,
                "version": self.query(self.source, "SELECT VERSION()").strip(),
                "dump_sha256": hashlib.sha256(sql).hexdigest(),
                "table_counts": counts,
            },
            "stores": {
                name: {
                    "stream_sha256": hashlib.sha256(payloads[name]).hexdigest(),
                    "stream_bytes": len(payloads[name]),
                }
                for name in ("results", "evidence", "prefect")
            },
            "links": baseline,
        }
        payloads["metadata"] = json.dumps(metadata, ensure_ascii=False, sort_keys=True).encode()

        def chunks(value):
            for offset in range(0, len(value), sections.CHUNK):
                yield value[offset : offset + sections.CHUNK]

        def rechunk(source):
            for part in source:
                yield from chunks(part)

        key = secrets.token_hex(32).encode()
        archive = root / "synthetic.encrypted"
        packed = sections.pack_sections([(name, chunks(payloads[name])) for name in sections.NAMES])
        stream.seal_stream(rechunk(packed), key, archive, max_plain_bytes=16 * 1024 * 1024)
        self.assertNotIn(b"SYNTHETIC-RESULT-ONLY", archive.read_bytes())
        if not HELPER:
            raise RuntimeError("Explicit isolated Python helper image is required")
        helper_id = (
            run(["docker", "image", "inspect", HELPER, "--format", "{{.Id}}"]).decode().strip()
        )
        report = restore.verify_archive(
            archive, key, image_id, helper_id, include_html_evidence=True
        )
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["original_defects"]["result_missing"], 4)
        self.assertEqual(
            report["html_evidence"],
            {
                f"{html_id}/evaluation/report.html": {
                    "kind": "file",
                    "size": len(html_bytes),
                    "sha256": hashlib.sha256(html_bytes).hexdigest(),
                    "stream_verified": True,
                }
            },
        )

        for suffix, encrypted, candidate_key in (
            ("key", archive.read_bytes(), secrets.token_hex(32).encode()),
            ("truncated", archive.read_bytes()[:-1], key),
            ("modified", archive.read_bytes()[:-1] + bytes([archive.read_bytes()[-1] ^ 1]), key),
        ):
            damaged = root / ("damaged-" + suffix)
            damaged.write_bytes(encrypted)
            damaged.chmod(0o600)
            with self.assertRaises(stream.StreamError):
                with closing(stream.open_stream(damaged, candidate_key, 16 * 1024 * 1024)) as data:
                    next(data)
            with self.assertRaises(restore.RestoreError):
                restore.verify_archive(damaged, candidate_key, image_id, helper_id)
            self.assertFalse(any(restored.iterdir()))

        with closing(stream.open_stream(archive, key, 16 * 1024 * 1024)) as data:
            plaintext = b"".join(data)
        # A corrupt section trailer may invoke the parser's callback. Keep every
        # untrusted byte disposable until all section digests have been checked.
        corrupted = plaintext[:-1] + bytes([plaintext[-1] ^ 1])
        staging = {name: bytearray() for name in sections.NAMES}

        def stage(name, chunk):
            if chunk is not None:
                staging[name].extend(chunk)

        with self.assertRaises(ValueError):
            sections.unpack_sections(io.BytesIO(corrupted), stage)
        self.assertFalse(any(restored.iterdir()))

        malicious = payloads["results"].replace(b'"result.json"', b'"../escape"')
        self.assertNotEqual(malicious, payloads["results"])
        unsafe_root = root / "unsafe-restored"
        unsafe_root.mkdir()
        with self.assertRaises(ValueError):
            volume.restore(unsafe_root, io.BytesIO(malicious))
        self.assertFalse((root / "escape").exists())

        decoded = {name: bytearray() for name in sections.NAMES}

        def consume(name, chunk):
            if chunk is not None:
                decoded[name].extend(chunk)

        sections.unpack_sections(io.BytesIO(plaintext), consume)
        self.assertEqual(json.loads(decoded["metadata"]), metadata)
        for name, path in (
            ("results", root / "results-restored"),
            ("evidence", root / "evidence-restored"),
            ("prefect", restored),
        ):
            if name != "prefect":
                path.mkdir()
            volume.restore(path, io.BytesIO(decoded[name]))
        self.assertEqual(
            (root / "results-restored" / "result.json").read_bytes(),
            (result / "result.json").read_bytes(),
        )
        return bytes(decoded["mysql"])

    def test_real_mysql_shared_seed_database_copy_requires_all_evidence(self):
        self.schema_and_data()
        seed = json.loads(state_links.SEED.read_bytes())
        self.query(
            self.source, "INSERT INTO auth_user VALUES (2," + quote(seed["reviewer"]) + ",false)"
        )
        seeded = []
        for record in seed["records"]:
            if record["model"] != "evaluations.evaluationrun":
                continue
            request = record["pk"]
            fields = record["fields"]
            seeded.append(request)
            values = (
                quote(UUID(request).hex),
                quote(fields["status"]),
                quote(UUID(fields["prefect_flow_run_id"]).hex),
                quote(fields["dataset_id"]),
                quote(fields["execution_mode"]),
                quote(fields["execution_spec_sha256"]),
                quote(fields["evaluation_run_id"]),
                quote(json.dumps(fields["summary"], ensure_ascii=False)),
                "NULL",
                quote(json.dumps(fields["execution_spec"], ensure_ascii=False)),
                "2",
                quote(fields["candidate_capture_id"]),
                quote(fields["reference_capture_id"]),
            )
            self.query(
                self.source,
                "INSERT INTO evaluations_evaluationrun VALUES (" + ",".join(values) + ")",
            )
        for proof in seed["legacy_reports"]:
            values = (
                quote(UUID(proof["run_id"]).hex),
                quote(proof["manifest_sha256"]),
                quote(proof["report_sha256"]),
            )
            self.query(
                self.source,
                "INSERT INTO evaluations_evaluationlegacyreportverification VALUES ("
                + ",".join(values)
                + ")",
            )
        rows = []
        for item in seed["artifacts"]:
            run, name = item["path"].split("/", 1)
            raw = (state_links.SEED.parent / item["file"]).read_bytes()
            rows.append(
                "("
                + ",".join(
                    (
                        quote(UUID(run).hex),
                        quote(name),
                        quote(item["sha256"]),
                        str(len(raw)),
                        "0x" + raw.hex(),
                    )
                )
                + ")"
            )
        self.query(
            self.source, "INSERT INTO evaluations_evaluationartifact VALUES " + ",".join(rows)
        )
        source = links.capture_links(
            lambda sql: self.query(self.source, sql), {}, {}, shared_copy=links.verified_shared_copy
        )
        self.assertEqual(set(source["shared_reviews"]), set(seeded))
        self.assertTrue(all(run not in source["missing"]["prefect_unverified"] for run in seeded))
        self.assertTrue(all(run not in source["missing"]["result_invalid"] for run in seeded))
        self.target = self.start_mysql()
        self.dump_restore()
        restored = links.capture_links(
            lambda sql: self.query(self.target, sql), {}, {}, shared_copy=links.verified_shared_copy
        )
        links.compare_links(source, restored)
        live = next(
            record["pk"]
            for record in seed["records"]
            if record["model"] == "evaluations.evaluationrun"
            and record["fields"]["execution_mode"] == "live"
        )
        self.query(
            self.target,
            "DELETE FROM evaluations_evaluationartifact WHERE run_id="
            + quote(UUID(live).hex)
            + " AND name='capture/capture.json'",
        )
        invalid = links.capture_links(
            lambda sql: self.query(self.target, sql), {}, {}, shared_copy=links.verified_shared_copy
        )
        self.assertIn(live, invalid["missing"]["prefect_unverified"])
        with self.assertRaises(ValueError):
            links.compare_links(source, invalid)

    def test_real_mysql_restore_with_legacy_and_database_artifacts_preserves_wal_and_defects(self):
        legacy_entries = self.schema_and_data()
        original, restored = self.prefect_copies()
        source_prefect = links.prefect_metadata(original)

        def query(sql):
            return self.query(self.source, sql).strip()

        schedule.guard_window(query, now=datetime(2025, 12, 31, 23, 0, tzinfo=UTC))
        with self.assertRaises(ValueError):
            schedule.guard_window(query, now=datetime(2026, 1, 1, 0, 20, tzinfo=UTC))
        source = links.capture_links(lambda sql: self.query(self.source, sql), source_prefect, {})
        self.assertEqual(len(source["missing"]["result_missing"]), 4)
        self.assertIsNone(next(iter(source["records"]["schedules"].values()))["paused_at"])
        self.assertIsNone(next(iter(source["records"]["reservations"].values()))["closed_at"])

        def archive_restore(sql):
            return self.archive_roundtrip(sql, original, restored, source)

        self.dump_restore(archive_restore)
        restored_prefect = links.prefect_metadata(restored)
        self.assertEqual(source_prefect, restored_prefect)
        actual = links.capture_links(lambda sql: self.query(self.target, sql), restored_prefect, {})
        self.assertEqual(
            links.compare_links(source, actual)["original_defects"]["result_missing"], 4
        )
        self.query(
            self.target,
            "DELETE FROM evaluations_evaluationartifact WHERE name='evaluation/comparison.json'",
        )
        with self.assertRaises(ValueError):
            links.compare_links(
                source,
                links.capture_links(lambda sql: self.query(self.target, sql), restored_prefect, {}),
            )
        self.assertEqual(
            len(
                links.capture_links(lambda sql: self.query(self.source, sql), source_prefect, {})[
                    "missing"
                ]["result_missing"]
            ),
            4,
        )
        for identity in (self.source, self.target):
            self.query(
                identity,
                "DROP TABLE evaluations_evaluationartifactwriter, "
                "evaluations_evaluationartifact, evaluations_evaluationlegacyreportverification",
            )
        legacy_id = "target-coverage-20260907-v1"
        for identity in (self.source, self.target):
            self.query(
                identity,
                "UPDATE evaluations_evaluationrun SET dataset_id="
                + quote(legacy_id)
                + ",candidate_capture_id="
                + quote(legacy_id)
                + ",reference_capture_id="
                + quote(legacy_id)
                + " WHERE id="
                + quote(UUID(self.ids[0]).hex),
            )
        legacy_request = entry(
            {
                "request_id": self.ids[0],
                "prefect_flow_run_id": self.flows[0],
                "dataset_id": legacy_id,
                "execution_mode": "live",
                "execution_spec_sha256": "a" * 64,
            }
        )
        legacy_comparison = entry({"evaluation_run_id": "b" * 32, "current": {"completed": True}})
        report_raw = b"<html>synthetic legacy result</html>"
        legacy_report = {
            "kind": "file",
            "size": len(report_raw),
            "sha256": hashlib.sha256(report_raw).hexdigest(),
            "data": base64.b64encode(report_raw).decode(),
        }
        legacy_manifest = entry(
            {
                "status": "completed",
                "execution_spec_sha256": "a" * 64,
                "evaluation_run_id": "b" * 32,
                "artifact_sha256": {"report.html": legacy_report["sha256"]},
            }
        )
        legacy_entries = {
            self.ids[0] + "/" + name: value
            for name, value in {
                "request.json": legacy_request,
                "evaluation/manifest.json": legacy_manifest,
                "evaluation/comparison.json": legacy_comparison,
                "evaluation/report.html": legacy_report,
            }.items()
        }
        legacy_source = links.capture_links(
            lambda sql: self.query(self.source, sql), source_prefect, legacy_entries
        )
        legacy_restored = links.capture_links(
            lambda sql: self.query(self.target, sql), restored_prefect, legacy_entries
        )
        self.assertFalse(legacy_source["artifact_schema"])
        self.assertEqual(
            links.compare_links(legacy_source, legacy_restored)["original_defects"][
                "result_missing"
            ],
            4,
        )
        broken = dict(restored_prefect)
        broken.pop(self.flows[0])
        with self.assertRaises(ValueError):
            links.compare_links(
                legacy_source,
                links.capture_links(
                    lambda sql: self.query(self.target, sql), broken, legacy_entries
                ),
            )


if __name__ == "__main__":
    unittest.main()
