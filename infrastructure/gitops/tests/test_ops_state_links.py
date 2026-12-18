"""Completed evaluation links, including real encrypted MySQL/SQLite/file restore."""

import base64
import copy
import gzip
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.backup.scripts import ops_state_links as links
from infrastructure.backup.scripts import ops_state_snapshot as snapshot
from test_ops_db_snapshot import payload as db_payload
from test_ops_runtime_keys import payload as key_payload
from test_ops_runtime_keys import receipt as synthetic_receipt

REQUEST = "12345678-1234-4234-8234-123456789abc"
FLOW = "23456789-1234-4234-8234-123456789abc"
EVALUATION = "a" * 32
SPEC = {"schema_version": 1, "dataset": {"name": "합성 🧪"}}
SPEC_HASH = hashlib.sha256(
    json.dumps(SPEC, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()
SUMMARY = {"completed": True, "한글": [None, "검증"]}
ROW = {
    "id": REQUEST.replace("-", ""),
    "flow_id": FLOW.replace("-", ""),
    "evaluation_run_id": EVALUATION,
    "dataset_id": "fixture",
    "execution_mode": "replay",
    "execution_spec": SPEC,
    "execution_spec_sha256": SPEC_HASH,
    "summary": SUMMARY,
}


def artifacts(root):
    target = root / REQUEST / "evaluation"
    target.mkdir(parents=True)
    marker = {key: ROW[key] for key in ("dataset_id", "execution_mode", "execution_spec")}
    marker.update(request_id=REQUEST, prefect_flow_run_id=FLOW, execution_spec_sha256=SPEC_HASH)
    (target.parent / "request.json").write_text(json.dumps(marker), encoding="utf-8")
    raw = json.dumps({"evaluation_run_id": EVALUATION, "current": SUMMARY}).encode()
    report = "<html>복원 검사 🧪</html>".encode()
    (target / "comparison.json").write_bytes(raw)
    (target / "report.html").write_bytes(report)
    manifest = {
        "status": "completed",
        "execution_spec_sha256": SPEC_HASH,
        "evaluation_run_id": EVALUATION,
        "artifact_sha256": {
            "comparison.json": hashlib.sha256(raw).hexdigest(),
            "report.html": hashlib.sha256(report).hexdigest(),
        },
    }
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return snapshot.files.collect(root)


def prefect(root):
    db = sqlite3.connect(root / "prefect.db")
    db.executescript("""
CREATE TABLE alembic_version(version_num TEXT PRIMARY KEY);
INSERT INTO alembic_version VALUES ('synthetic');
CREATE TABLE deployment_schedule(active INTEGER);
INSERT INTO deployment_schedule VALUES (0);
CREATE TABLE deployment(id TEXT PRIMARY KEY);
INSERT INTO deployment VALUES ('deployment');
CREATE TABLE flow_run(id TEXT PRIMARY KEY, state_type TEXT, parameters TEXT, deployment_id TEXT);
CREATE TABLE flow_run_state(id TEXT PRIMARY KEY, flow_run_id TEXT, type TEXT);
""")
    db.execute(
        "INSERT INTO flow_run VALUES (?,?,?,?)",
        (FLOW.replace("-", ""), "COMPLETED", json.dumps({"request_id": REQUEST}), "deployment"),
    )
    db.execute("INSERT INTO flow_run_state VALUES (?,?,?)", ("state", FLOW, "COMPLETED"))
    db.commit()
    db.close()
    return snapshot.files.collect(root)


class ReceiptLedgerTests(unittest.TestCase):
    def test_reads_only_canonical_ledger_states_and_correction_bytes(self):
        evidence = b'{"synthetic":"correction"}'
        rows = [
            {
                "run_id": REQUEST.replace("-", ""),
                "sequence": 0,
                "settled": 1,
                "correction_sha256": None,
                "correction_raw": None,
            },
            {
                "run_id": REQUEST.replace("-", ""),
                "sequence": 1,
                "settled": 0,
                "correction_sha256": hashlib.sha256(evidence).hexdigest(),
                "correction_raw": base64.b64encode(evidence).decode(),
            },
            {
                "run_id": REQUEST.replace("-", ""),
                "sequence": 2,
                "settled": 0,
                "correction_sha256": None,
                "correction_raw": None,
            },
        ]
        tables = "evaluations_evaluationbudgetcall\nevaluations_evaluationusagecorrection"
        with patch.object(
            links.database,
            "query",
            side_effect=[tables, "\n".join(json.dumps(row) for row in rows)],
        ):
            ledger = links.receipt_ledger(["restored-db"])
        self.assertEqual(ledger[(REQUEST, 0)], {"state": "settled"})
        self.assertEqual(
            ledger[(REQUEST, 1)],
            {"state": "corrected", "raw": evidence, "sha256": hashlib.sha256(evidence).hexdigest()},
        )
        self.assertEqual(ledger[(REQUEST, 2)], {"state": "unsettled"})

    def test_corrupt_correction_and_incomplete_schema_are_rejected(self):
        tables = "evaluations_evaluationbudgetcall\nevaluations_evaluationusagecorrection"
        bad = {
            "run_id": REQUEST.replace("-", ""),
            "sequence": 0,
            "settled": 0,
            "correction_sha256": "0" * 64,
            "correction_raw": base64.b64encode(b"other").decode(),
        }
        with (
            patch.object(links.database, "query", side_effect=[tables, json.dumps(bad)]),
            self.assertRaises(ValueError),
        ):
            links.receipt_ledger(["restored-db"])
        with (
            patch.object(
                links.database, "query", return_value="evaluations_evaluationusagecorrection"
            ),
            self.assertRaises(ValueError),
        ):
            links.receipt_ledger(["restored-db"])
        with patch.object(links.database, "query", return_value=""):
            self.assertEqual(links.receipt_ledger(["restored-db"]), {})


class LinkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.entries = artifacts(self.root)

    def evidence(self, rows=None, entries=None):
        rows = [ROW] if rows is None else rows
        entries = self.entries if entries is None else entries
        seed = json.loads(links.SEED.read_bytes())
        seed_ids = {
            item["pk"] for item in seed["records"] if item["model"] == "evaluations.evaluationrun"
        }
        use_database = any(str(links.UUID(row["id"])) in seed_ids for row in rows)

        def restored_artifacts(_command, run_id):
            if run_id not in seed_ids:
                return {}, False, None
            files = {
                item["path"].split("/", 1)[1]: base64.b64decode(entries[item["path"]]["data"])
                for item in seed["artifacts"]
                if item["path"].startswith(run_id + "/") and item["path"] in entries
            }
            proof = next(item for item in seed["legacy_reports"] if item["run_id"] == run_id)
            certificate = {key: proof[key] for key in ("manifest_sha256", "report_sha256")}
            return files, True, certificate

        with (
            patch.object(
                links.database,
                "query",
                return_value="\n".join(json.dumps(row) for row in rows),
            ) as query,
            patch.object(links, "database_artifacts", side_effect=restored_artifacts),
        ):
            result = links.completed_evidence(
                ["restored-db"], entries, database_schema=use_database
            )
        query.assert_called_once_with(["restored-db"], links.COMPLETED)
        return result

    def test_db_ids_select_artifacts_and_no_private_data_is_returned(self):
        expected = self.evidence()
        self.assertEqual(
            expected,
            {
                REQUEST: {
                    "flow_id": FLOW,
                    "report_sha256": self.entries[REQUEST + "/evaluation/report.html"]["sha256"],
                }
            },
        )
        self.assertNotIn("execution_spec", json.dumps(expected))

    def test_database_json_and_certificate_keep_exact_integrity(self):
        base = self.root / REQUEST
        source = {
            name: (base / name).read_bytes()
            for name in ("request.json", "evaluation/manifest.json", "evaluation/comparison.json")
        }
        manifest = json.loads(source["evaluation/manifest.json"])
        html_hash = manifest["artifact_sha256"]["report.html"]
        certificate = {
            "manifest_sha256": hashlib.sha256(source["evaluation/manifest.json"]).hexdigest(),
            "report_sha256": html_hash,
        }
        with (
            patch.object(links.database, "query", return_value=json.dumps(ROW)),
            patch.object(links, "database_artifacts", return_value=(source, True, certificate)),
        ):
            result = links.completed_evidence(["restored-db"], {}, database_schema=True)
            self.assertEqual(result[REQUEST]["result_store"], "database")
            self.assertEqual(
                result[REQUEST]["comparison_sha256"],
                hashlib.sha256(source["evaluation/comparison.json"]).hexdigest(),
            )
        with (
            patch.object(links.database, "query", return_value=json.dumps(ROW)),
            patch.object(
                links,
                "database_artifacts",
                return_value=(source, True, certificate | {"manifest_sha256": "0" * 64}),
            ),
            self.assertRaises(ValueError),
        ):
            links.completed_evidence(["restored-db"], {}, database_schema=True)
        manifest.update(report_format="comparison-json-v1", report="comparison.json")
        del manifest["artifact_sha256"]["report.html"]
        source["evaluation/manifest.json"] = json.dumps(manifest).encode()
        with (
            patch.object(links.database, "query", return_value=json.dumps(ROW)),
            patch.object(links, "database_artifacts", return_value=(source, True, None)),
        ):
            result = links.completed_evidence(["restored-db"], {}, database_schema=True)
            self.assertEqual(result[REQUEST]["result_store"], "database")
            source["evaluation/comparison.json"] += b" "
            with self.assertRaises(ValueError):
                links.completed_evidence(["restored-db"], {}, database_schema=True)

    def test_database_comparison_restore_checks_the_run_field_without_an_artifact(self):
        base = self.root / REQUEST
        source = {
            name: (base / name).read_bytes()
            for name in ("request.json", "evaluation/manifest.json")
        }
        comparison = {"schema_version": 2, "evaluation_run_id": EVALUATION, "current": SUMMARY}
        raw = json.dumps(comparison, sort_keys=True, separators=(",", ":")).encode()
        expected_hash = hashlib.sha256(raw).hexdigest()
        manifest = json.loads(source["evaluation/manifest.json"])
        manifest.update(
            report_format="evaluation-run-comparison-v1",
            comparison_sha256=expected_hash,
            artifact_sha256={},
        )
        source["evaluation/manifest.json"] = json.dumps(manifest).encode()
        with (
            patch.object(
                links.database,
                "query",
                side_effect=[
                    json.dumps(ROW),
                    json.dumps(comparison),
                    json.dumps(ROW),
                    json.dumps(comparison | {"bad": True}),
                ],
            ),
            patch.object(links, "database_artifacts", return_value=(source, True, None)),
        ):
            result = links.completed_evidence(["restored-db"], {}, database_schema=True)
            self.assertEqual(result[REQUEST]["comparison_sha256"], expected_hash)
            with self.assertRaisesRegex(ValueError, "comparison differs"):
                links.completed_evidence(["restored-db"], {}, database_schema=True)

    def test_empty_results_requires_matching_migration_proof_and_no_pending_journals(self):
        inventory = [
            {
                "run_id": REQUEST.replace("-", ""),
                "name": "capture/capture.json",
                "sha256": "a" * 64,
                "byte_size": 4,
            }
        ]
        raw = json.dumps(
            inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        proof = json.dumps(
            {"complete": 1, "inventory": inventory, "sha256": hashlib.sha256(raw).hexdigest()}
        )
        tables = "\n".join(
            sorted(links.ARTIFACT_TABLES | {"evaluations_evaluationartifactimportproof"})
        )
        with patch.object(links.database, "query", side_effect=[tables, proof, "0", "0"]):
            links.check_empty_results_proof(["db"])
        for values in (
            [tables, proof, "1"],
            [tables, proof, "0", "1"],
            [tables, proof.replace('"complete": 1', '"complete": 0')],
            [""],
            [tables, ""],
        ):
            with (
                self.subTest(values=values),
                patch.object(links.database, "query", side_effect=values),
                self.assertRaises(ValueError),
            ):
                links.check_empty_results_proof(["db"])

    def test_no_completed_evaluations_need_explicit_empty_permission(self):
        with patch.object(links.database, "query", return_value=""):
            with self.assertRaises(ValueError):
                links.completed_evidence(["db"], {}, database_schema=True)
            self.assertEqual(
                links.completed_evidence(["db"], {}, database_schema=True, allow_empty=True), {}
            )

    def test_database_integrity_always_checks_completed_import_inventory(self):
        inventory = [
            {
                "run_id": REQUEST.replace("-", ""),
                "name": "고아/result.json",
                "sha256": "a" * 64,
                "byte_size": 4,
            }
        ]
        raw = json.dumps(
            inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        proof = json.dumps(
            {"complete": 1, "inventory": inventory, "sha256": hashlib.sha256(raw).hexdigest()}
        )
        tables = "\n".join(sorted(links.ARTIFACT_TABLES | {links.IMPORT_PROOF_TABLE}))
        with patch.object(links.database, "query", side_effect=[tables, "0", "0", proof, "0"]):
            self.assertTrue(links.check_database_artifacts(["db"]))
        with (
            patch.object(links.database, "query", side_effect=[tables, "0", "0", proof, "1"]),
            self.assertRaisesRegex(ValueError, "missing"),
        ):
            links.check_database_artifacts(["db"])
        incomplete = json.dumps({"complete": 0, "inventory": [], "sha256": ""})
        with patch.object(links.database, "query", side_effect=[tables, "0", "0", incomplete]):
            self.assertTrue(links.check_database_artifacts(["db"]))

    def test_all_database_artifacts_are_checked_including_orphans(self):
        tables = "\n".join(sorted(links.ARTIFACT_TABLES))
        with patch.object(links.database, "query", side_effect=[tables, "0", "0"]):
            self.assertTrue(links.check_database_artifacts(["restored-db"]))
        with (
            patch.object(links.database, "query", side_effect=[tables, "1"]),
            self.assertRaises(ValueError),
        ):
            links.check_database_artifacts(["restored-db"])
        with (
            patch.object(links.database, "query", side_effect=[tables, "0", "1"]),
            self.assertRaises(ValueError),
        ):
            links.check_database_artifacts(["restored-db"])
        with (
            patch.object(links.database, "query", return_value="evaluations_evaluationartifact"),
            self.assertRaises(ValueError),
        ):
            links.check_database_artifacts(["restored-db"])

    def shared_rows(self):
        seed = json.loads(links.SEED.read_bytes())
        for item in seed["artifacts"]:
            source = links.SEED.parent / item["file"]
            raw = (
                gzip.decompress(source.read_bytes())
                if source.suffix == ".gz"
                else source.read_bytes()
            )
            target = self.root / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        rows = []
        for item in seed["records"]:
            if item["model"] == "evaluations.evaluationrun":
                fields = item["fields"]
                rows.append(
                    {
                        **{
                            key: fields[key]
                            for key in (
                                "evaluation_run_id",
                                "dataset_id",
                                "execution_mode",
                                "execution_spec",
                                "execution_spec_sha256",
                                "summary",
                            )
                        },
                        "id": item["pk"],
                        "flow_id": fields["prefect_flow_run_id"],
                        "requester_username": seed["reviewer"],
                        "requester_active": 0,
                    }
                )
        return rows, snapshot.files.collect(self.root)

    def test_exact_shared_seed_and_local_history_are_distinguished(self):
        shared, entries = self.shared_rows()
        expected = self.evidence([ROW, *shared], entries)
        self.assertNotIn("shared_review_copy", expected[REQUEST])
        self.assertEqual(snapshot.probe.prefect_runs(expected), {REQUEST: expected[REQUEST]})
        for row in shared:
            proof = expected[row["id"]]["shared_review_copy"]
            self.assertEqual(
                proof["seed_sha256"],
                hashlib.sha256(links.SEED.read_bytes()).hexdigest(),
            )
            self.assertGreaterEqual(proof["artifacts_verified"], 5)
            self.assertEqual(
                set(proof["legacy_report_proof"]), {"manifest_sha256", "report_sha256"}
            )

    def test_same_ids_from_active_or_different_requester_still_require_prefect(self):
        shared, entries = self.shared_rows()
        for change in (
            {"requester_active": 1},
            {"requester_username": "local-operator"},
        ):
            with self.subTest(change=change):
                row = shared[0] | change
                expected = self.evidence([row], entries)
                self.assertNotIn("shared_review_copy", expected[row["id"]])
                self.assertEqual(snapshot.probe.prefect_runs(expected), expected)

    def test_shared_identity_or_any_seed_artifact_mismatch_is_rejected(self):
        shared, entries = self.shared_rows()
        for change in (
            {"flow_id": str(uuid4())},
            {"summary": {}},
            {"dataset_id": "other"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                links.shared_review_copy(shared[0] | change, entries)
        # This file is outside the four normal DB/report linkage checks. Even a
        # self-consistently rehashed archive must match the reviewed seed bytes.
        path = self.root / shared[0]["id"] / "evaluation/results.json"
        path.write_bytes(b'{"changed":true}')
        with self.assertRaisesRegex(ValueError, "source seed"):
            self.evidence(shared, snapshot.files.collect(self.root))
        path.unlink()
        with self.assertRaises((KeyError, ValueError)):
            self.evidence(shared, snapshot.files.collect(self.root))

    @unittest.skipUnless(os.name == "posix", "Ownership restoration requires Linux")
    def test_mixed_shared_copies_preserve_reports_without_fabricating_prefect_history(
        self,
    ):
        shared, entries = self.shared_rows()
        expected = self.evidence([ROW, *shared], entries)
        with (
            tempfile.TemporaryDirectory() as source,
            tempfile.TemporaryDirectory() as target,
        ):
            pref = prefect(Path(source))
            result = snapshot.files.restore(Path(target), pref, "prefect", expected)
            self.assertEqual(result["matched_executions"], 1)
        with tempfile.TemporaryDirectory() as target:
            result = snapshot.files.restore(Path(target), entries, "results", expected)
            self.assertEqual(result["matched_executions"], 3)
        # Removing the real local execution remains a hard failure.
        with (
            tempfile.TemporaryDirectory() as source,
            tempfile.TemporaryDirectory() as target,
        ):
            root = Path(source)
            prefect(root)
            with closing(sqlite3.connect(root / "prefect.db")) as db, db:
                db.execute("DELETE FROM flow_run")
            with self.assertRaisesRegex(ValueError, "not preserved"):
                snapshot.files.restore(
                    Path(target), snapshot.files.collect(root), "prefect", expected
                )

    def test_shared_v3_database_only_seed_has_verifiable_legacy_report_proof(self):
        shared, entries = self.shared_rows()
        seed = json.loads(links.SEED.read_bytes())
        records = {}
        for row in shared:
            run_id = row["id"]
            files = {
                item["path"].split("/", 1)[1]: base64.b64decode(entries[item["path"]]["data"])
                for item in seed["artifacts"]
                if item["path"].startswith(run_id + "/")
            }
            proof = next(item for item in seed["legacy_reports"] if item["run_id"] == run_id)
            records[run_id] = (
                files,
                True,
                {key: proof[key] for key in ("manifest_sha256", "report_sha256")},
            )
        with (
            patch.object(links.database, "query", return_value="\n".join(map(json.dumps, shared))),
            patch.object(
                links, "database_artifacts", side_effect=lambda _cmd, run_id: records[run_id]
            ),
        ):
            expected = links.completed_evidence(["restored-db"], {}, database_schema=True)
            self.assertEqual({row["result_store"] for row in expected.values()}, {"database"})
            self.assertEqual(
                sorted(
                    row["shared_review_copy"]["artifacts_verified"] for row in expected.values()
                ),
                [5, 7],
            )
            self.assertEqual(snapshot.probe.prefect_runs(expected), {})
            bad = dict(records)
            files, owner, certificate = bad[shared[0]["id"]]
            bad[shared[0]["id"]] = files, owner, certificate | {"report_sha256": "0" * 64}
            with patch.object(
                links, "database_artifacts", side_effect=lambda _cmd, run_id: bad[run_id]
            ):
                with self.assertRaises(ValueError):
                    links.completed_evidence(["restored-db"], {}, database_schema=True)

    def test_shared_v3_rejects_missing_repeated_or_tampered_report_proof(self):
        shared, entries = self.shared_rows()
        row = next(item for item in shared if item["execution_mode"] == "replay")
        seed = json.loads(links.SEED.read_bytes())
        original = next(item for item in seed["legacy_reports"] if item["run_id"] == row["id"])
        for replacement in (
            None,
            original | {"report_sha256": "0" * 64},
            original | {"manifest_sha256": "f" * 64},
            [original, original],
        ):
            changed = copy.deepcopy(seed)
            changed["legacy_reports"] = [
                item for item in changed["legacy_reports"] if item["run_id"] != row["id"]
            ]
            if isinstance(replacement, list):
                changed["legacy_reports"].extend(replacement)
            elif replacement is not None:
                changed["legacy_reports"].append(replacement)
            with self.subTest(replacement=replacement), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "seed.json"
                path.write_text(json.dumps(changed), encoding="utf-8")
                with patch.object(links, "SEED", path), self.assertRaises(ValueError):
                    links.shared_review_copy(row, entries)

    def test_shared_v2_requires_html_and_keeps_legacy_provenance_shape(self):
        shared, entries = self.shared_rows()
        row = next(item for item in shared if item["execution_mode"] == "replay")
        seed = json.loads(links.SEED.read_bytes())
        seed["schema_version"] = 2
        report = b"synthetic legacy report"
        path = row["id"] + "/evaluation/report.html"
        sha = hashlib.sha256(report).hexdigest()
        seed["artifacts"].append({"path": path, "file": path, "size": len(report), "sha256": sha})
        entries[path] = {
            "kind": "file",
            "size": len(report),
            "sha256": sha,
            "data": base64.b64encode(report).decode(),
        }
        manifest_path = row["id"] + "/evaluation/manifest.json"
        manifest = json.loads(base64.b64decode(entries[manifest_path]["data"]))
        manifest["artifact_sha256"]["report.html"] = sha
        manifest_raw = json.dumps(manifest).encode()
        manifest_sha = hashlib.sha256(manifest_raw).hexdigest()
        entries[manifest_path] = {
            "kind": "file",
            "size": len(manifest_raw),
            "sha256": manifest_sha,
            "data": base64.b64encode(manifest_raw).decode(),
        }
        manifest_seed = next(item for item in seed["artifacts"] if item["path"] == manifest_path)
        manifest_seed.update(size=len(manifest_raw), sha256=manifest_sha)
        with tempfile.TemporaryDirectory() as folder:
            seed_path = Path(folder) / "seed.json"
            seed_path.write_text(json.dumps(seed), encoding="utf-8")
            with patch.object(links, "SEED", seed_path):
                provenance = links.shared_review_copy(row, entries)
                self.assertEqual(set(provenance), {"seed_id", "seed_sha256", "artifacts_verified"})
                self.assertEqual(provenance["artifacts_verified"], 6)
                with patch.object(links.database, "query", return_value=json.dumps(row)):
                    expected = links.completed_evidence(
                        ["restored-db"], entries, database_schema=False
                    )
                self.assertEqual(expected[row["id"]]["report_sha256"], sha)
                self.assertEqual(snapshot.probe.prefect_runs(expected), {})
                without_report = dict(entries)
                del without_report[path]
                with self.assertRaises(KeyError):
                    links.shared_review_copy(row, without_report)

    def test_shared_provenance_v3_proof_cannot_weaken_v2_requirements(self):
        run = {"flow_id": FLOW, "report_sha256": "a" * 64}
        old = {"seed_id": "seed", "seed_sha256": "b" * 64, "artifacts_verified": 6}
        self.assertEqual(
            snapshot.probe.expected_runs({REQUEST: run | {"shared_review_copy": old}})[REQUEST][
                "flow_id"
            ],
            FLOW,
        )
        proof = {"manifest_sha256": "c" * 64, "report_sha256": "a" * 64}
        for invalid in (
            old | {"artifacts_verified": 5},
            old | {"legacy_report_proof": None},
            old | {"legacy_report_proof": "bad"},
            old | {"legacy_report_proof": proof | {"report_sha256": "f" * 64}},
            old | {"legacy_report_proof": proof, "artifacts_verified": 4},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                snapshot.probe.expected_runs({REQUEST: run | {"shared_review_copy": invalid}})
        valid = old | {"legacy_report_proof": proof, "artifacts_verified": 5}
        self.assertEqual(
            snapshot.probe.prefect_runs({REQUEST: run | {"shared_review_copy": valid}}), {}
        )
        database = {
            "flow_id": FLOW,
            "result_store": "database",
            "manifest_sha256": "c" * 64,
            "comparison_sha256": "d" * 64,
        }
        self.assertEqual(
            snapshot.probe.prefect_runs({REQUEST: database | {"shared_review_copy": valid}}), {}
        )
        database["manifest_sha256"] = "e" * 64
        with self.assertRaises(ValueError):
            snapshot.probe.expected_runs({REQUEST: database | {"shared_review_copy": valid}})

    def test_empty_duplicate_unsupported_or_changed_db_evidence_fails(self):
        for rows in (
            [],
            [ROW, ROW],
            [ROW, ROW | {"id": uuid4().hex}],
            [ROW | {"execution_spec": {}}],
            [ROW | {"execution_spec_sha256": "0" * 64}],
            [ROW | {"evaluation_run_id": "b" * 32}],
            [ROW | {"dataset_id": "other"}],
            [ROW | {"summary": {"completed": True}}],
            [ROW | {"flow_id": None}],
        ):
            with self.subTest(rows=rows), self.assertRaises((ValueError, KeyError, TypeError)):
                self.evidence(rows)

    def test_all_completed_rows_are_checked_and_missing_files_fail(self):
        with self.assertRaises(KeyError):
            self.evidence([ROW, ROW | {"id": uuid4().hex, "flow_id": uuid4().hex}])
        for name in self.entries:
            if self.entries[name]["kind"] == "file":
                entries = copy.deepcopy(self.entries)
                del entries[name]
                with self.subTest(name=name), self.assertRaises(KeyError):
                    self.evidence(entries=entries)

    def test_rehashed_file_tampering_still_fails_db_or_manifest_link(self):
        base = self.root / REQUEST
        for name, change in (
            ("request.json", lambda row: row.update(prefect_flow_run_id=str(uuid4()))),
            ("request.json", lambda row: row.update(execution_spec={"changed": True})),
            ("evaluation/manifest.json", lambda row: row.update(status="failed")),
            ("evaluation/comparison.json", lambda row: row.update(evaluation_run_id="b" * 32)),
        ):
            target = base / name
            original = target.read_bytes()
            row = json.loads(original)
            change(row)
            target.write_text(json.dumps(row), encoding="utf-8")
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.evidence(entries=snapshot.files.collect(self.root))
            target.write_bytes(original)
        (base / "evaluation/report.html").write_bytes(b"a different report")
        with self.assertRaises(ValueError):
            self.evidence(entries=snapshot.files.collect(self.root))

    @unittest.skipUnless(os.name == "posix", "Ownership restoration requires Linux")
    def test_restored_prefect_matches_request_deployment_and_completed_history(self):
        expected = self.evidence()
        for change in (
            None,
            "DELETE FROM flow_run",
            "UPDATE flow_run SET parameters='{}'",
            "DELETE FROM deployment",
            "DELETE FROM flow_run_state",
            "UPDATE flow_run SET state_type='FAILED'",
        ):
            with (
                self.subTest(change=change),
                tempfile.TemporaryDirectory() as source,
                tempfile.TemporaryDirectory() as target,
            ):
                root = Path(source)
                entries = prefect(root)
                if change:
                    with sqlite3.connect(root / "prefect.db") as db:
                        db.execute(change)
                    entries = snapshot.files.collect(root)
                    with self.assertRaises(ValueError):
                        snapshot.files.restore(Path(target), entries, "prefect", expected)
                else:
                    result = snapshot.files.restore(Path(target), entries, "prefect", expected)
                    self.assertEqual(result["matched_executions"], 1)
                self.assertEqual(snapshot.files.collect(root), entries)

    @unittest.skipUnless(os.name == "posix", "Ownership restoration requires Linux")
    def test_result_restore_requires_every_expected_report(self):
        expected = self.evidence()
        for changed in (False, True):
            with tempfile.TemporaryDirectory() as target:
                if changed:
                    expected[REQUEST]["report_sha256"] = "0" * 64
                    with self.assertRaises(ValueError):
                        snapshot.files.restore(Path(target), self.entries, "results", expected)
                else:
                    result = snapshot.files.restore(Path(target), self.entries, "results", expected)
                    self.assertEqual(result["matched_executions"], 1)


@unittest.skipUnless(
    os.environ.get("OPS_DB_SNAPSHOT_MYSQL_IMAGE")
    and os.environ.get("OPS_VOLUME_SNAPSHOT_TEST_IMAGE"),
    "Real cross-store restore requires both explicitly selected fixture images",
)
class DockerLinkTests(unittest.TestCase):
    def test_encrypted_mysql_results_prefect_bundle_verifies_links_and_preserves_source(self):
        self.verify_encrypted_bundle(mixed=False)

    def test_encrypted_mixed_database_legacy_files_and_import_proof(self):
        self.verify_encrypted_bundle(mixed=True)

    def verify_encrypted_bundle(self, *, mixed):
        database = snapshot.database
        image = os.environ["OPS_DB_SNAPSHOT_MYSQL_IMAGE"]
        helper = os.environ["OPS_VOLUME_SNAPSHOT_TEST_IMAGE"]
        root_password = secrets.token_hex(32)
        app_password = "synthetic_복원_'_\\_$_password_1234567890"
        identity = (
            database.storage.run(
                [
                    "docker",
                    "create",
                    "--pull=never",
                    "--network=none",
                    "--memory=512m",
                    "--pids-limit=128",
                    "--tmpfs=/var/lib/mysql:rw,nosuid,size=384m",
                    "--env",
                    "MYSQL_ROOT_PASSWORD",
                    "--env",
                    "MYSQL_DATABASE=govbiz_ops",
                    image,
                    "--mysqlx=0",
                    "--performance-schema=OFF",
                    "--innodb-buffer-pool-size=64M",
                    "--skip-log-bin",
                ],
                env={**os.environ, "MYSQL_ROOT_PASSWORD": root_password},
            )
            .decode()
            .strip()
        )
        self.assertRegex(identity, r"^[a-f0-9]{64}$")
        try:
            database.storage.run(["docker", "start", identity])
            command = ["docker", "exec", "-i", identity, *database.storage.AUTH]
            deadline = time.monotonic() + 90
            while True:
                try:
                    version = database.query(command, "SELECT VERSION();")
                    break
                except database.storage.SnapshotError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(1)
            database.query(
                command,
                "SET SESSION sql_mode=''; SET @create_account=CONCAT("
                "'CREATE USER ''govbiz_ops''@''%'' IDENTIFIED WITH caching_sha2_password BY ',"
                "QUOTE(UNHEX('" + app_password.encode().hex() + "')));"
                "PREPARE create_account FROM @create_account; EXECUTE create_account;"
                "DEALLOCATE PREPARE create_account;",
            )
            authentication = database.read_accounts(command)
            database.query(
                command,
                """
CREATE TABLE django_migrations (id int PRIMARY KEY, name varchar(255)) CHARACTER SET utf8mb4;
INSERT INTO django_migrations VALUES (1,'0017_input_token_budget');
CREATE TABLE auth_user (
 id int PRIMARY KEY, username varchar(255), is_active boolean) CHARACTER SET utf8mb4;
INSERT INTO auth_user VALUES (1,'합성 사용자',true);
CREATE TABLE evaluations_evaluationrun (
 id char(32) PRIMARY KEY, prefect_flow_run_id char(32), evaluation_run_id varchar(32),
 dataset_id varchar(64), execution_mode varchar(16), execution_spec json,
 execution_spec_sha256 varchar(64), summary json, status varchar(16), requested_by_id int);
CREATE TABLE evaluations_evaluationbudgetreservation (id int PRIMARY KEY, closed_at datetime);
""",
            )
            values = [
                ROW[key]
                for key in (
                    "id",
                    "flow_id",
                    "evaluation_run_id",
                    "dataset_id",
                    "execution_mode",
                    "execution_spec",
                    "execution_spec_sha256",
                    "summary",
                )
            ] + ["COMPLETED", "1"]
            literals = [
                "_utf8mb4 0x"
                + (json.dumps(value) if isinstance(value, dict) else value).encode().hex()
                for value in values
            ]
            database.query(
                command,
                "INSERT INTO evaluations_evaluationrun VALUES (" + ",".join(literals) + ");",
            )
            if mixed:
                mixed_request = "34567890-1234-4234-8234-123456789abc"
                mixed_flow = "45678901-1234-4234-8234-123456789abc"
                mixed_evaluation = "b" * 32
                mixed_row = dict(
                    ROW,
                    id=mixed_request.replace("-", ""),
                    flow_id=mixed_flow.replace("-", ""),
                    evaluation_run_id=mixed_evaluation,
                )
                mixed_values = [
                    mixed_row[key]
                    for key in (
                        "id",
                        "flow_id",
                        "evaluation_run_id",
                        "dataset_id",
                        "execution_mode",
                        "execution_spec",
                        "execution_spec_sha256",
                        "summary",
                    )
                ] + ["COMPLETED", "1"]
                mixed_literals = [
                    "_utf8mb4 0x"
                    + (json.dumps(value) if isinstance(value, dict) else value).encode().hex()
                    for value in mixed_values
                ]
                database.query(
                    command,
                    "INSERT INTO evaluations_evaluationrun VALUES ("
                    + ",".join(mixed_literals)
                    + ");",
                )
                database.query(
                    command,
                    """
CREATE TABLE evaluations_evaluationartifact (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, run_id CHAR(32),
 name VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin,
 content LONGBLOB, sha256 CHAR(64), byte_size BIGINT UNSIGNED, version BIGINT UNSIGNED);
CREATE TABLE evaluations_evaluationartifactwriter (
 run_id CHAR(32) PRIMARY KEY, journal_synced BOOL NOT NULL);
CREATE TABLE evaluations_evaluationlegacyreportverification (
 run_id CHAR(32) PRIMARY KEY, manifest_sha256 CHAR(64), report_sha256 CHAR(64));
CREATE TABLE evaluations_evaluationartifactimportproof (
 id SMALLINT PRIMARY KEY, complete BOOL, inventory JSON, inventory_sha256 CHAR(64));
CREATE TABLE evaluations_evaluationbudgetcall (
 id BIGINT PRIMARY KEY, reservation_id CHAR(32), sequence SMALLINT, settled_at DATETIME NULL);
CREATE TABLE evaluations_evaluationusagecorrection (
 call_id BIGINT PRIMARY KEY, evidence_sha256 CHAR(64), evidence_raw TEXT);
""",
                )

                def payloads(row, request, flow, evaluation, *, html):
                    marker = {
                        key: row[key] for key in ("dataset_id", "execution_mode", "execution_spec")
                    }
                    marker.update(
                        request_id=request,
                        prefect_flow_run_id=flow,
                        execution_spec_sha256=SPEC_HASH,
                    )
                    comparison = json.dumps(
                        {"evaluation_run_id": evaluation, "current": SUMMARY}
                    ).encode()
                    manifest = {
                        "status": "completed",
                        "execution_spec_sha256": SPEC_HASH,
                        "evaluation_run_id": evaluation,
                        "artifact_sha256": {
                            "comparison.json": hashlib.sha256(comparison).hexdigest()
                        },
                    }
                    if html:
                        manifest["artifact_sha256"]["report.html"] = hashlib.sha256(
                            "<html>복원 검사 🧪</html>".encode()
                        ).hexdigest()
                    else:
                        manifest.update(
                            report_format="comparison-json-v1", report="comparison.json"
                        )
                    return {
                        "request.json": json.dumps(marker).encode(),
                        "evaluation/manifest.json": json.dumps(manifest).encode(),
                        "evaluation/comparison.json": comparison,
                    }

                historical = payloads(ROW, REQUEST, FLOW, EVALUATION, html=True)
                historical["capture/usage-0.json"] = base64.b64decode(
                    synthetic_receipt("retired_synthetic_" + "z" * 40)["data"]
                )
                orphan_request = "56789012-1234-4234-8234-123456789abc"
                orphan = {"inputs/고아.json": '{"질문":"보존"}'.encode()}
                current = payloads(
                    mixed_row, mixed_request, mixed_flow, mixed_evaluation, html=False
                )
                inventory = []
                for run, records in (
                    (REQUEST, historical),
                    (mixed_request, current),
                    (orphan_request, orphan),
                ):
                    for name, content in records.items():
                        digest = hashlib.sha256(content).hexdigest()
                        database.query(
                            command,
                            "INSERT INTO evaluations_evaluationartifact "
                            "(run_id,name,content,sha256,byte_size,version) VALUES ("
                            + ",".join(
                                [
                                    "_utf8mb4 0x" + run.replace("-", "").encode().hex(),
                                    "_utf8mb4 0x" + name.encode().hex(),
                                    "0x" + content.hex(),
                                    "_utf8mb4 0x" + digest.encode().hex(),
                                    str(len(content)),
                                    "1",
                                ]
                            )
                            + ");",
                        )
                        if run != mixed_request:
                            inventory.append(
                                {
                                    "run_id": run.replace("-", ""),
                                    "name": name,
                                    "sha256": digest,
                                    "byte_size": len(content),
                                }
                            )
                inventory.sort(key=lambda item: (item["run_id"], item["name"]))
                census = json.dumps(
                    inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode()
                old_manifest = historical["evaluation/manifest.json"]
                old_html_sha = hashlib.sha256("<html>복원 검사 🧪</html>".encode()).hexdigest()
                database.query(
                    command,
                    "INSERT INTO evaluations_evaluationlegacyreportverification VALUES ("
                    f"'{REQUEST.replace('-', '')}','{hashlib.sha256(old_manifest).hexdigest()}',"
                    f"'{old_html_sha}');"
                    "INSERT INTO evaluations_evaluationartifactwriter VALUES ("
                    f"'{mixed_request.replace('-', '')}',1);"
                    "INSERT INTO evaluations_evaluationartifactimportproof VALUES (1,1,"
                    "_utf8mb4 0x" + census.hex() + ",'" + hashlib.sha256(census).hexdigest() + "');"
                    "INSERT INTO evaluations_evaluationbudgetcall VALUES (1,"
                    f"'{REQUEST.replace('-', '')}',0,NOW());",
                )
            sql = database.dump(command)
            data = db_payload() | {
                "mysql_image": image,
                "mysql_version": version,
                "sql": sql,
                "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
                "table_counts": database.inventory(command),
            }
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                stores = {}
                for kind, fixture in (("results", artifacts), ("prefect", prefect)):
                    target = root / kind
                    target.mkdir()
                    stores[kind] = {"image": helper, "entries": fixture(target)}
                if mixed:
                    receipt_path = root / "results" / REQUEST / "capture" / "usage-0.json"
                    receipt_path.parent.mkdir(parents=True)
                    receipt_path.write_bytes(historical["capture/usage-0.json"])
                    stores["results"]["entries"] = snapshot.files.collect(root / "results")
                    with sqlite3.connect(root / "prefect/prefect.db") as db:
                        db.execute(
                            "INSERT INTO flow_run VALUES (?,?,?,?)",
                            (
                                mixed_flow.replace("-", ""),
                                "COMPLETED",
                                json.dumps({"request_id": mixed_request}),
                                "deployment",
                            ),
                        )
                        db.execute(
                            "INSERT INTO flow_run_state VALUES (?,?,?)",
                            ("state-two", mixed_flow, "COMPLETED"),
                        )
                    stores["prefect"]["entries"] = snapshot.files.collect(root / "prefect")
                payload = {
                    "schema_version": 1,
                    "scope": snapshot.SCOPE,
                    "database": data,
                    "stores": stores,
                }
                runtime = key_payload() | {"image": helper, "database_accounts": authentication}
                runtime["keys"].update(database=app_password, mysql_root=root_password)
                runtime["proof"] = snapshot.runtime_keys.run_probe(runtime, "capture")
                payload["runtime_keys"] = runtime
                key = secrets.token_hex(32).encode()
                database.storage.exclusive(root / "key", key)
                database.storage.exclusive(root / "state.enc", database.storage.seal(payload, key))
                result = snapshot.verify(
                    root / "state.enc",
                    root / "key",
                    completed_links=True,
                    verify_runtime_keys=True,
                    database_login=True,
                )
                self.assertTrue(result["cross_store_business_links_verified"])
                self.assertEqual(result["matched_completed_evaluations"], 2 if mixed else 1)
                self.assertTrue(result["cleanup_complete"])
                self.assertFalse(result["full_backup_verified"])
                self.assertFalse(result["application_started"])
                login = result["runtime_key_checks"]["database_login_checks"]
                self.assertTrue(result["runtime_key_checks"]["database_login_verified"])
                self.assertTrue(login["source_authentication_hashes_restored"])
                self.assertTrue(login["root_login_verified"])
                self.assertTrue(login["application_login_verified"])
                self.assertTrue(login["wrong_passwords_rejected"])
                self.assertFalse(login["source_grants_restored"])
                for store in result["stores"].values():
                    self.assertEqual(store["matched_executions"], 2 if mixed else 1)
                if mixed:
                    checks = result["runtime_key_checks"]
                    self.assertEqual(checks["unauthenticated_usage_receipts"], 1)
                    self.assertEqual(
                        checks["usage_receipt_classification"]["unauthenticated_settled"], 1
                    )
                    self.assertEqual(checks["usage_receipt_classification"]["duplicate_copies"], 1)
                    self.assertFalse(checks["usage_receipt_signatures_verified"])
                    orphan_raw = orphan["inputs/고아.json"]
                    orphan_name = "inputs/고아.json"
                    orphan_id = database.query(
                        command,
                        "SELECT id FROM evaluations_evaluationartifact WHERE "
                        f"run_id='{orphan_request.replace('-', '')}' AND "
                        "BINARY name=BINARY _utf8mb4 0x" + orphan_name.encode().hex() + ";",
                    )
                    self.assertTrue(orphan_id.isdecimal())
                    database.query(
                        command,
                        "DELETE FROM evaluations_evaluationartifact WHERE id=" + orphan_id + ";",
                    )
                    bad_sql = database.dump(command)
                    bad_counts = database.inventory(command)
                    database.query(
                        command,
                        "INSERT INTO evaluations_evaluationartifact "
                        "(id,run_id,name,content,sha256,byte_size,version) VALUES ("
                        + ",".join(
                            [
                                orphan_id,
                                "_utf8mb4 0x" + orphan_request.replace("-", "").encode().hex(),
                                "_utf8mb4 0x" + orphan_name.encode().hex(),
                                "0x" + orphan_raw.hex(),
                                "_utf8mb4 0x"
                                + hashlib.sha256(orphan_raw).hexdigest().encode().hex(),
                                str(len(orphan_raw)),
                                "1",
                            ]
                        )
                        + ");",
                    )
                    self.assertEqual(database.dump(command), sql)
                    broken = copy.deepcopy(payload)
                    broken["database"].update(
                        sql=bad_sql,
                        sql_sha256=hashlib.sha256(bad_sql.encode()).hexdigest(),
                        table_counts=bad_counts,
                    )
                    bad_archive = root / "missing-orphan.enc"
                    database.storage.exclusive(bad_archive, database.storage.seal(broken, key))
                    with self.assertRaisesRegex(ValueError, "Migrated artifact is missing"):
                        snapshot.verify(bad_archive, root / "key", completed_links=True)
                self.assertNotIn(REQUEST, json.dumps(result))
                self.assertNotIn(SPEC_HASH, json.dumps(result))
                for password in (root_password, app_password):
                    self.assertNotIn(password, json.dumps(result))
                for account in authentication["accounts"]:
                    self.assertNotIn(account["authentication_hex"], json.dumps(result))
                for field in ("database", "mysql_root"):
                    broken = copy.deepcopy(payload)
                    broken["runtime_keys"]["keys"][field] = secrets.token_hex(32)
                    bad_archive = root / (field + ".enc")
                    database.storage.exclusive(bad_archive, database.storage.seal(broken, key))
                    with (
                        self.subTest(field=field),
                        self.assertRaisesRegex(ValueError, "cannot authenticate"),
                    ):
                        snapshot.verify(
                            bad_archive, root / "key", verify_runtime_keys=True, database_login=True
                        )
                for kind, store in stores.items():
                    self.assertEqual(snapshot.files.collect(root / kind), store["entries"])
            self.assertEqual(database.dump(command), sql)
            self.assertEqual(database.read_accounts(command), authentication)
        finally:
            database.storage.run(["docker", "rm", "--force", "--volumes", identity])


if __name__ == "__main__":
    unittest.main()
