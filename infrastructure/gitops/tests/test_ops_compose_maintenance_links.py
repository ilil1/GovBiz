import base64
import copy
import gzip
import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_links as links
from infrastructure.backup.scripts import ops_state_links as state_links


def payload(value):
    raw = json.dumps(value, sort_keys=True).encode()
    return {
        "kind": "file",
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "data": base64.b64encode(raw).decode(),
    }


class SharedSeedDbTests(unittest.TestCase):
    def setUp(self):
        seed = json.loads(state_links.SEED.read_bytes())
        self.rows = {key: [] for key in links.QUERIES}
        self.extra = {}
        self.seed = seed
        self.volume = {}
        for item in seed["records"]:
            if item["model"] != "evaluations.evaluationrun":
                continue
            run, fields = item["pk"], item["fields"]
            self.rows["runs"].append(
                {
                    "id": run,
                    "flow_id": fields["prefect_flow_run_id"],
                    "status": fields["status"],
                    "dataset_id": fields["dataset_id"],
                    "mode": fields["execution_mode"],
                    "spec_sha256": fields["execution_spec_sha256"],
                    "evaluation_id": fields["evaluation_run_id"],
                    "summary": fields["summary"],
                    "execution_spec": fields["execution_spec"],
                    "execution_mode": fields["execution_mode"],
                    "execution_spec_sha256": fields["execution_spec_sha256"],
                    "evaluation_run_id": fields["evaluation_run_id"],
                    "requester_username": seed["reviewer"],
                    "requester_active": 0,
                    "candidate_id": fields["candidate_capture_id"],
                    "reference_id": fields["reference_capture_id"],
                }
            )
            proof = next(x for x in seed["legacy_reports"] if x["run_id"] == run)
            self.rows["certificates"].append(
                {
                    "id": UUID(run).hex,
                    "manifest_sha256": proof["manifest_sha256"],
                    "report_sha256": proof["report_sha256"],
                }
            )
        for item in seed["artifacts"]:
            run, name = item["path"].split("/", 1)
            raw = (state_links.SEED.parent / item["file"]).read_bytes()
            row = {
                "id": UUID(run).hex + "/" + name,
                "run_id": UUID(run).hex,
                "name": name,
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "data": base64.b64encode(raw).decode(),
            }
            self.volume[item["path"]] = {
                "kind": "file",
                "size": row["size"],
                "sha256": row["sha256"],
                "data": row["data"],
            }
            if name in {"request.json", "evaluation/manifest.json", "evaluation/comparison.json"}:
                self.rows["artifacts"].append(row)
            else:
                self.extra.setdefault(UUID(run).hex, []).append(row)

    def query(self, sql):
        if sql.startswith("SELECT table_name FROM information_schema"):
            return (
                "evaluations_evaluationartifact\nevaluations_evaluationartifactwriter\n"
                "evaluations_evaluationlegacyreportverification"
            )
        for key, value in links.QUERIES.items():
            if value == sql:
                return "\n".join(json.dumps(row) for row in self.rows[key])
        for run, rows in self.extra.items():
            if "WHERE run_id='" + run + "'" in sql:
                return "\n".join(json.dumps(row) for row in rows)
        raise AssertionError("Unexpected synthetic query")

    def capture(self, volume=None):
        return links.capture_links(
            self.query, {}, volume or {}, shared_copy=links.verified_shared_copy
        )

    def test_database_only_shared_v3_with_certificate_is_verified(self):
        result = self.capture()
        self.assertEqual(len(result["shared_reviews"]), 2)
        self.assertEqual(result["missing"]["prefect_unverified"], [])
        self.assertEqual(result["missing"]["result_missing"], [])
        self.assertEqual(result["missing"]["result_invalid"], [])
        self.assertEqual(
            sorted(x["artifacts_verified"] for x in result["shared_reviews"].values()), [5, 7]
        )
        self.assertEqual(links.compare_links(result, copy.deepcopy(result))["records"]["runs"], 2)

    def test_restored_run_comparison_is_checked_without_a_separate_artifact(self):
        run_id = self.rows["runs"][0]["id"]
        run_hex = UUID(run_id).hex
        self.rows["writers"].append({"id": run_hex})
        files = {r["name"]: r for r in self.rows["artifacts"] if r["run_id"] == run_hex}
        report = files["evaluation/comparison.json"]
        self.rows["artifacts"].remove(report)
        comparison = json.loads(base64.b64decode(report["data"]))
        manifest_row = files["evaluation/manifest.json"]
        manifest = json.loads(base64.b64decode(manifest_row["data"]))
        raw = json.dumps(comparison, sort_keys=True, separators=(",", ":")).encode()
        manifest.update(
            report_format="evaluation-run-comparison-v1",
            comparison_sha256=hashlib.sha256(raw).hexdigest(),
            artifact_sha256={},
        )
        manifest_row.update(payload(manifest))

        def query(sql):
            if sql == f"SELECT comparison FROM evaluations_evaluationrun WHERE id='{run_hex}';":
                return json.dumps(comparison)
            return self.query(sql)

        result = links.capture_links(query, {}, {})
        self.assertNotIn(run_id, result["missing"]["result_invalid"])
        self.assertNotIn(run_id, result["missing"]["result_missing"])
        comparison["extra"] = "changed"
        self.assertIn(run_id, links.capture_links(query, {}, {})["missing"]["result_invalid"])

    def test_missing_or_tampered_db_artifact_never_falls_back_to_volume(self):
        run = next(key for key, rows in self.extra.items() if len(rows) > 2)
        saved = self.extra[run].pop()
        result = self.capture(self.volume)
        self.assertIn(str(UUID(run)), result["missing"]["prefect_unverified"])
        self.extra[run].append(saved | {"data": base64.b64encode(b"tampered").decode()})
        result = self.capture(self.volume)
        self.assertIn(str(UUID(run)), result["missing"]["prefect_unverified"])

    def test_missing_or_tampered_certificate_is_not_a_verified_shared_seed(self):
        for replacement in (None, "0" * 64):
            original = copy.deepcopy(self.rows["certificates"])
            run = self.rows["runs"][0]["id"]
            if replacement is None:
                self.rows["certificates"] = self.rows["certificates"][1:]
            else:
                self.rows["certificates"][0]["report_sha256"] = replacement
            with self.subTest(replacement=replacement):
                result = self.capture()
                self.assertIn(run, result["missing"]["prefect_unverified"])
            self.rows["certificates"] = original

    def test_v2_database_seed_requires_matching_bounded_html_bytes(self):
        row = next(x for x in self.rows["runs"] if x["execution_mode"] == "replay")
        run, run_hex = row["id"], UUID(row["id"]).hex
        self.rows["runs"] = [row]
        self.rows["artifacts"] = [x for x in self.rows["artifacts"] if x["run_id"] == run_hex]
        self.rows["certificates"] = [x for x in self.rows["certificates"] if x["id"] == run_hex]
        seed = copy.deepcopy(self.seed)
        seed["schema_version"] = 2
        report = b"synthetic archived report"
        report_sha = hashlib.sha256(report).hexdigest()
        manifest_row = next(
            x for x in self.rows["artifacts"] if x["name"] == "evaluation/manifest.json"
        )
        manifest = json.loads(base64.b64decode(manifest_row["data"]))
        manifest["artifact_sha256"]["report.html"] = report_sha
        raw = json.dumps(manifest).encode()
        manifest_sha = hashlib.sha256(raw).hexdigest()
        manifest_row.update(size=len(raw), sha256=manifest_sha, data=base64.b64encode(raw).decode())
        self.rows["certificates"][0].update(manifest_sha256=manifest_sha, report_sha256=report_sha)
        manifest_seed = next(
            x for x in seed["artifacts"] if x["path"] == run + "/evaluation/manifest.json"
        )
        manifest_seed.update(size=len(raw), sha256=manifest_sha)
        relative = run + "/evaluation/report.html.gz"
        seed["artifacts"].append(
            {
                "path": run + "/evaluation/report.html",
                "file": relative,
                "size": len(report),
                "sha256": report_sha,
            }
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            file = root / relative
            file.parent.mkdir(parents=True)
            file.write_bytes(gzip.compress(report))
            seed_path = root / "seed.json"
            seed_path.write_text(json.dumps(seed), encoding="utf-8")
            with patch.object(state_links, "SEED", seed_path):
                valid = self.capture()
                self.assertIn(run, valid["shared_reviews"])
                self.assertEqual(valid["shared_reviews"][run]["artifacts_verified"], 6)
                file.write_bytes(gzip.compress(b"tampered"))
                invalid = self.capture()
                self.assertIn(run, invalid["missing"]["prefect_unverified"])

    def test_trusted_seed_rejects_escaped_paths_and_oversized_gzip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(ValueError):
                links.trusted_seed_artifact(
                    root, {"file": "../outside", "size": 1, "sha256": "a" * 64}
                )
            compressed = root / "large.gz"
            compressed.write_bytes(gzip.compress(b"x" * (8 * 1024 * 1024 + 1)))
            with self.assertRaises(ValueError):
                links.trusted_seed_artifact(
                    root, {"file": "large.gz", "size": 0, "sha256": "a" * 64}
                )


class MaintenanceLinksTests(unittest.TestCase):
    def setUp(self):
        self.run, self.flow, self.deployment = (str(uuid4()) for _ in range(3))
        self.schedule, self.occurrence = (str(uuid4()) for _ in range(2))
        self.data = {key: [] for key in links.QUERIES}
        self.data["runs"] = [
            {
                "id": self.run,
                "flow_id": self.flow,
                "status": "COMPLETED",
                "dataset_id": "fixture",
                "mode": "live",
                "spec_sha256": "a" * 64,
                "evaluation_id": "b" * 32,
                "summary": {"completed": True},
                "source_id": None,
            }
        ]
        self.data["schedules"] = [
            {
                "id": self.schedule,
                "paused_at": None,
                "request": {"model": "test"},
                "max_usage": {"calls": 5},
                "daily_at": "09:30:00",
            }
        ]
        self.data["occurrences"] = [
            {
                "id": self.occurrence,
                "schedule_id": self.schedule,
                "run_id": self.run,
                "status": "SUBMITTED",
            }
        ]
        self.data["reservations"] = [{"id": self.run, "closed_at": None, "max_calls": 5}]
        self.prefect = {
            self.flow: {
                "state": "COMPLETED",
                "request_id": self.run,
                "deployment_id": self.deployment,
                "deployment_exists": True,
                "states": ["COMPLETED"],
            }
        }
        comparison = payload({"evaluation_run_id": "b" * 32, "current": {"completed": True}})
        manifest = payload(
            {
                "status": "completed",
                "execution_spec_sha256": "a" * 64,
                "evaluation_run_id": "b" * 32,
                "report_format": "comparison-json-v1",
                "report": "comparison.json",
                "artifact_sha256": {"comparison.json": comparison["sha256"]},
            }
        )
        request = payload(
            {
                "request_id": self.run,
                "prefect_flow_run_id": self.flow,
                "dataset_id": "fixture",
                "execution_mode": "live",
                "execution_spec_sha256": "a" * 64,
            }
        )
        self.entries = {
            self.run + "/request.json": request,
            self.run + "/evaluation/manifest.json": manifest,
            self.run + "/evaluation/comparison.json": comparison,
        }

    def capture(self):
        def query(sql):
            if sql.startswith("SELECT table_name FROM information_schema"):
                return (
                    "evaluations_evaluationartifact\nevaluations_evaluationartifactwriter\n"
                    "evaluations_evaluationlegacyreportverification"
                )
            key = next(key for key, value in links.QUERIES.items() if value == sql)
            return "\n".join(json.dumps(row) for row in self.data[key])

        return links.capture_links(query, self.prefect, self.entries)

    def test_active_plan_and_open_reservation_are_compared_without_mutation(self):
        source = self.capture()
        self.assertEqual(
            links.compare_links(source, copy.deepcopy(source))["original_defects"][
                "result_missing"
            ],
            0,
        )
        changed = copy.deepcopy(source)
        changed["records"]["schedules"][self.schedule]["paused_at"] = "2026-01-01"
        with self.assertRaises(ValueError):
            links.compare_links(source, changed)
        self.assertIsNone(self.data["reservations"][0]["closed_at"])

    def test_existing_missing_is_reported_but_new_missing_fails(self):
        del self.entries[self.run + "/evaluation/comparison.json"]
        source = self.capture()
        self.assertEqual(
            links.compare_links(source, copy.deepcopy(source))["original_defects"][
                "result_missing"
            ],
            1,
        )
        self.prefect = {}
        with self.assertRaises(ValueError):
            links.compare_links(source, self.capture())

    def test_result_tampering_and_db_owned_no_fallback(self):
        source = self.capture()
        self.entries[self.run + "/request.json"] = payload({"request_id": "wrong"})
        with self.assertRaises(ValueError):
            links.compare_links(source, self.capture())
        self.data["writers"] = [{"id": self.run, "journal_synced": 1}]
        self.assertEqual(self.capture()["missing"]["result_missing"], [self.run])

    def test_missing_legacy_html_is_reported_as_original_missing(self):
        comparison = self.entries[self.run + "/evaluation/comparison.json"]
        manifest = payload(
            {
                "status": "completed",
                "execution_spec_sha256": "a" * 64,
                "evaluation_run_id": "b" * 32,
                "artifact_sha256": {
                    "comparison.json": comparison["sha256"],
                    "report.html": "c" * 64,
                },
            }
        )
        self.entries[self.run + "/evaluation/manifest.json"] = manifest
        captured = self.capture()
        self.assertEqual(captured["missing"]["result_missing"], [self.run])
        self.assertEqual(
            links.compare_links(captured, copy.deepcopy(captured))["original_defects"][
                "result_missing"
            ],
            1,
        )

    def test_prefect_flow_mismatch_and_incomplete_history(self):
        self.prefect[self.flow]["states"] = []
        self.assertEqual(self.capture()["missing"]["prefect_invalid"], [self.run])
        self.prefect[self.flow]["states"] = ["COMPLETED"]
        self.prefect[self.flow]["request_id"] = str(uuid4())
        self.assertEqual(self.capture()["missing"]["prefect_invalid"], [self.run])

    def test_legacy_schema_and_authenticated_shared_review(self):
        def query(sql):
            if sql.startswith("SELECT table_name FROM information_schema"):
                return ""
            key = next(key for key, value in links.QUERIES.items() if value == sql)
            return "\n".join(json.dumps(row) for row in self.data[key])

        evidence = {"seed_id": "synthetic", "artifacts_verified": 6}
        captured = links.capture_links(
            query, {}, self.entries, shared_copy=lambda row, entries: evidence
        )
        self.assertFalse(captured["artifact_schema"])
        self.assertEqual(captured["shared_reviews"][self.run], evidence)
        self.assertEqual(captured["missing"]["prefect_missing"], [])
        unverified = links.capture_links(query, {}, self.entries)
        self.assertEqual(unverified["missing"]["prefect_unverified"], [self.run])
        unknown = links.capture_links(
            query, {}, self.entries, shared_copy=lambda row, entries: None
        )
        self.assertEqual(unknown["missing"]["prefect_missing"], [self.run])

    def test_sqlite_read_includes_committed_wal(self):
        with (
            tempfile.TemporaryDirectory() as source,
            tempfile.TemporaryDirectory() as restored,
        ):
            path = Path(source) / "prefect.db"
            db = sqlite3.connect(path)
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""CREATE TABLE deployment(id TEXT);
                CREATE TABLE flow_run(id TEXT, state_type TEXT, parameters TEXT,
                    deployment_id TEXT);
                CREATE TABLE flow_run_state(flow_run_id TEXT, type TEXT);""")
            db.execute("INSERT INTO deployment VALUES(?)", (self.deployment,))
            db.execute(
                "INSERT INTO flow_run VALUES(?,?,?,?)",
                (
                    self.flow,
                    "COMPLETED",
                    json.dumps({"request_id": self.run}),
                    self.deployment,
                ),
            )
            db.execute("INSERT INTO flow_run_state VALUES(?,?)", (self.flow, "COMPLETED"))
            db.commit()
            self.assertTrue((Path(source) / "prefect.db-wal").exists())
            for name in ("prefect.db", "prefect.db-wal", "prefect.db-shm"):
                shutil.copyfile(Path(source) / name, Path(restored) / name)
            self.assertEqual(links.prefect_metadata(restored), self.prefect)
            db.close()

    def test_sqlite_copy_including_active_schedule(self):
        with tempfile.TemporaryDirectory() as temp:
            db = sqlite3.connect(Path(temp) / "prefect.db")
            db.executescript("""CREATE TABLE deployment(id TEXT);
                CREATE TABLE flow_run(id TEXT, state_type TEXT, parameters TEXT,
                    deployment_id TEXT);
                CREATE TABLE flow_run_state(flow_run_id TEXT, type TEXT);
                CREATE TABLE deployment_schedule(active INTEGER);
                INSERT INTO deployment_schedule VALUES(1);""")
            db.execute("INSERT INTO deployment VALUES(?)", (self.deployment,))
            db.execute(
                "INSERT INTO flow_run VALUES(?,?,?,?)",
                (
                    self.flow,
                    "COMPLETED",
                    json.dumps({"request_id": self.run}),
                    self.deployment,
                ),
            )
            db.execute("INSERT INTO flow_run_state VALUES(?,?)", (self.flow, "COMPLETED"))
            db.commit()
            self.assertEqual(links.prefect_metadata(temp), self.prefect)
            with self.assertRaisesRegex(ValueError, "Active Prefect schedule"):
                links.prefect_quiescent(temp)
            db.execute("UPDATE deployment_schedule SET active=0")
            db.commit()
            self.assertEqual(links.prefect_quiescent(temp), self.prefect)
            db.execute("UPDATE flow_run SET state_type='RUNNING'")
            db.commit()
            with self.assertRaisesRegex(ValueError, "Unfinished Prefect flow"):
                links.prefect_quiescent(temp)
            db.close()

    def test_prefect_schedule_guard_reads_committed_wal_and_rejects_invalid_state(self):
        with (
            tempfile.TemporaryDirectory() as source,
            tempfile.TemporaryDirectory() as restored,
        ):
            db = sqlite3.connect(Path(source) / "prefect.db")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("CREATE TABLE deployment_schedule(active INTEGER)")
            db.execute("INSERT INTO deployment_schedule VALUES(1)")
            db.commit()

            def copy_wal():
                for name in ("prefect.db", "prefect.db-wal", "prefect.db-shm"):
                    shutil.copyfile(Path(source) / name, Path(restored) / name)

            copy_wal()
            self.assertEqual(links.prefect_active_schedules(restored), 1)
            db.execute("UPDATE deployment_schedule SET active=0")
            db.commit()
            copy_wal()
            self.assertEqual(links.prefect_active_schedules(restored), 0)
            db.execute("UPDATE deployment_schedule SET active=NULL")
            db.commit()
            copy_wal()
            with self.assertRaises(ValueError):
                links.prefect_active_schedules(restored)
            db.close()


if __name__ == "__main__":
    unittest.main()
