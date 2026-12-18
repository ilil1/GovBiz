"""Compare stopped Compose database, Prefect and result links in isolated copies."""

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

QUERIES = {
    "runs": """SELECT JSON_OBJECT('id', r.id, 'status', status, 'flow_id', prefect_flow_run_id,
      'dataset_id', dataset_id, 'mode', execution_mode, 'spec_sha256', execution_spec_sha256,
      'evaluation_id', evaluation_run_id, 'evaluation_run_id', evaluation_run_id,
      'summary', summary, 'source_id', source_run_id, 'execution_mode', execution_mode,
      'execution_spec', execution_spec, 'execution_spec_sha256', execution_spec_sha256,
      'requester_username', u.username, 'requester_active', u.is_active,
      'candidate_id', r.candidate_capture_id, 'reference_id', r.reference_capture_id)
      FROM evaluations_evaluationrun r LEFT JOIN auth_user u ON u.id=r.requested_by_id
      ORDER BY r.id LIMIT 100001;""",
    "schedules": """SELECT JSON_OBJECT('id', id, 'dataset_id', dataset_id,
      'active_dataset', active_dataset, 'request', request, 'max_usage', max_usage,
      'daily_at', daily_at, 'starts_on', starts_on, 'ends_on', ends_on,
      'paused_at', paused_at, 'requested_by', requested_by_id, 'paused_by', paused_by_id,
      'pause_request_id', pause_request_id, 'reason', reason, 'pause_reason', pause_reason)
      FROM evaluations_evaluationschedule ORDER BY id LIMIT 100001;""",
    "occurrences": """SELECT JSON_OBJECT('id', id, 'schedule_id', schedule_id,
      'scheduled_on', scheduled_on, 'status', status, 'reason_code', reason_code,
      'run_id', run_id) FROM evaluations_evaluationscheduleoccurrence ORDER BY id LIMIT 100001;""",
    "reservations": """SELECT JSON_OBJECT('id', run_id, 'budget_id', budget_id,
      'max_calls', max_calls, 'max_input_tokens', max_input_tokens,
      'max_output_tokens', max_output_tokens, 'reserved_input_tokens', reserved_input_tokens,
      'reserved_output_tokens', reserved_output_tokens,
      'worker_id', worker_id, 'closed_at', closed_at)
      FROM evaluations_evaluationbudgetreservation ORDER BY run_id LIMIT 100001;""",
    "writers": """SELECT JSON_OBJECT('id', run_id, 'flow_id', flow_id,
      'spec_hash', spec_hash, 'journal_synced', journal_synced)
      FROM evaluations_evaluationartifactwriter ORDER BY run_id LIMIT 100001;""",
    "certificates": """SELECT JSON_OBJECT('id', run_id, 'manifest_sha256', manifest_sha256,
      'report_sha256', report_sha256) FROM evaluations_evaluationlegacyreportverification
      ORDER BY run_id LIMIT 100001;""",
    "artifacts": """SELECT JSON_OBJECT('id', CONCAT(run_id, '/', name), 'run_id', run_id,
      'name', name, 'sha256', sha256, 'size', byte_size, 'data', TO_BASE64(content))
      FROM evaluations_evaluationartifact WHERE name IN
      ('request.json', 'evaluation/manifest.json', 'evaluation/comparison.json')
      ORDER BY run_id, name LIMIT 100001;""",
}


def _uuid(value):
    if not isinstance(value, str):
        raise TypeError("Invalid identity")
    return str(UUID(value))


def _rows(query, sql):
    raw = query(sql)
    if not isinstance(raw, str):
        raise TypeError("Invalid database response")
    lines = raw.splitlines()
    if len(lines) > 100000:
        raise ValueError("Too many records")
    result = {}
    for line in lines:
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in result:
            raise ValueError("Invalid or duplicate record")
        result[row["id"]] = row
    return result


def prefect_metadata(root):
    """Read only an isolated, complete copy including any committed SQLite WAL."""
    path = Path(root) / "prefect.db"
    if not path.is_file() or path.is_symlink():
        raise ValueError("Missing Prefect database")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid Prefect SQLite integrity")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Invalid Prefect SQLite references")
        rows = db.execute(
            "SELECT id, state_type, parameters, deployment_id FROM flow_run LIMIT 100001"
        ).fetchall()
        if len(rows) > 100000:
            raise ValueError("Too many Prefect flows")
        flows = {}
        for identity, state, parameters, deployment in rows:
            identity = _uuid(identity)
            params = json.loads(parameters)
            if identity in flows or not isinstance(params, dict):
                raise ValueError("Invalid Prefect flow")
            states = db.execute(
                "SELECT type FROM flow_run_state WHERE "
                "replace(flow_run_id, '-', '')=? ORDER BY type",
                (UUID(identity).hex,),
            ).fetchall()
            exists = bool(
                deployment
                and db.execute("SELECT 1 FROM deployment WHERE id=?", (deployment,)).fetchone()
            )
            flows[identity] = {
                "state": state,
                "request_id": params.get("request_id"),
                "deployment_id": _uuid(deployment) if deployment else None,
                "deployment_exists": exists,
                "states": [row[0] for row in states],
            }
        return flows


def prefect_active_schedules(root):
    """Inspect a stopped Prefect copy with its committed SQLite WAL included."""
    path = Path(root) / "prefect.db"
    if not path.is_file() or path.is_symlink():
        raise ValueError("Missing Prefect database")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid Prefect SQLite integrity")
        invalid = db.execute(
            "SELECT COUNT(*) FROM deployment_schedule "
            "WHERE active IS NULL OR typeof(active) != 'integer' OR active NOT IN (0, 1)"
        ).fetchone()[0]
        active = db.execute("SELECT COUNT(*) FROM deployment_schedule WHERE active = 1").fetchone()[
            0
        ]
        if invalid or type(active) is not int or active < 0:
            raise ValueError("Invalid Prefect schedule state")
        return active


def prefect_quiescent(root):
    """Reject any scheduled or unfinished Prefect work in the stopped copy."""
    if prefect_active_schedules(root):
        raise ValueError("Active Prefect schedule prevents maintenance")
    flows = prefect_metadata(root)
    if any(
        item["state"] not in {"COMPLETED", "FAILED", "CANCELLED", "CRASHED"}
        for item in flows.values()
    ):
        raise ValueError("Unfinished Prefect flow prevents maintenance")
    return flows


def _data(row):
    if type(row.get("size")) is not int or not 0 <= row["size"] <= 8 * 1024 * 1024:
        raise ValueError("Invalid artifact size")
    raw = base64.b64decode("".join(row["data"].splitlines()), validate=True)
    if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("Invalid artifact content")
    return raw


def trusted_seed_artifact(directory, item):
    """Read a bounded legacy seed artifact without trusting an arbitrary path."""
    import gzip
    from pathlib import PurePosixPath

    relative = PurePosixPath(item["file"])
    if relative.is_absolute() or ".." in relative.parts or "\\" in item["file"]:
        raise ValueError("Invalid legacy seed artifact path")
    try:
        source = (directory / relative).resolve(strict=True)
        if not source.is_relative_to(directory.resolve()):
            raise ValueError("Invalid legacy seed artifact path")
        opener = gzip.open if source.suffix == ".gz" else open
        with opener(source, "rb") as stream:
            data = stream.read(8 * 1024 * 1024 + 1)
    except (OSError, EOFError) as exc:
        raise ValueError("Legacy seed artifact cannot be read") from exc
    if (
        len(data) > 8 * 1024 * 1024
        or len(data) != item["size"]
        or hashlib.sha256(data).hexdigest() != item["sha256"]
    ):
        raise ValueError("Trusted legacy seed artifact differs")
    return data


def shared_database_entries(query, run, artifacts, writers, certificates, result_entries):
    """Use only DB bytes for an imported seed; never trust coincidentally stale files."""
    from infrastructure.backup.scripts.ops_state_links import SEED

    seed = json.loads(SEED.read_bytes())
    if run.get("requester_username") != seed.get("reviewer") or run.get("requester_active") != 0:
        return None
    request = _uuid(run["id"])
    if not any(
        item.get("model") == "evaluations.evaluationrun" and item.get("pk") == request
        for item in seed.get("records", [])
    ):
        return None
    database_owned = request in writers or any(run_id == request for run_id, _ in artifacts)
    if not database_owned:
        return None

    names = (
        "evaluation/results.json",
        "evaluation/evidently.json",
        "capture/capture.json",
        "reference-capture.json",
    )
    quoted = ", ".join("'" + name + "'" for name in names)
    sql = (
        "SELECT JSON_OBJECT('id', CONCAT(run_id, '/', name), 'run_id', run_id, "
        "'name', name, 'sha256', sha256, 'size', byte_size, 'data', TO_BASE64(content)) "
        "FROM evaluations_evaluationartifact WHERE run_id='" + UUID(request).hex + "' "
        "AND name IN (" + quoted + ") AND byte_size <= 8388608 "
        "AND OCTET_LENGTH(content) <= 8388608 ORDER BY name LIMIT 5;"
    )
    extra = _rows(query, sql)
    if len(extra) > len(names):
        raise ValueError("Unexpected shared seed database artifacts")
    selected = {name: row for (run_id, name), row in artifacts.items() if run_id == request}
    for row in extra.values():
        if _uuid(row["run_id"]) != request or row["name"] not in names or row["name"] in selected:
            raise ValueError("Unexpected shared seed database artifact")
        selected[row["name"]] = row
    entries = {}
    for name, row in selected.items():
        raw = _data(row)
        entries[request + "/" + name] = {
            "kind": "file",
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "data": base64.b64encode(raw).decode("ascii"),
        }

    # A seed manifest authenticates the historical HTML hash, but a DB-owned
    # result also needs its stored certificate or the original verified HTML.
    manifest_raw = _data(selected["evaluation/manifest.json"])
    manifest = json.loads(manifest_raw)
    report_hash = manifest["artifact_sha256"]["report.html"]
    certificate = certificates.get(request)
    if certificate:
        if (
            certificate["manifest_sha256"] != hashlib.sha256(manifest_raw).hexdigest()
            or certificate["report_sha256"] != report_hash
        ):
            raise ValueError("Shared seed report certificate differs")
    else:
        report = result_entries.get(request + "/evaluation/report.html")
        if not isinstance(report, dict) or report.get("kind") != "file":
            raise ValueError("Shared seed report evidence is missing")
        if report.get("stream_verified") is True:
            if type(report.get("size")) is not int or not 0 <= report["size"] <= 8 * 1024 * 1024:
                raise ValueError("Invalid shared seed report size")
            verified_hash = report.get("sha256")
        else:
            verified_hash = hashlib.sha256(_data(report)).hexdigest()
        if verified_hash != report_hash:
            raise ValueError("Shared seed report differs")

    if seed.get("schema_version") == 2:
        # Older seeds still include the compressed original report. A DB
        # certificate permits reconstructing it only from those trusted bytes.
        name = request + "/evaluation/report.html"
        items = [item for item in seed["artifacts"] if item["path"] == name]
        if len(items) != 1:
            raise ValueError("Missing legacy seed report")
        item = items[0]
        data = trusted_seed_artifact(SEED.parent, item)
        if item["sha256"] != report_hash:
            raise ValueError("Trusted legacy seed report differs")
        entries[name] = {
            "kind": "file",
            "size": len(data),
            "sha256": item["sha256"],
            "data": base64.b64encode(data).decode("ascii"),
            "stream_verified": True,
        }
    return entries


def capture_links(query, prefect, result_entries, *, shared_copy=None):
    """Capture private in-memory links; do not publish the returned contents."""
    tables_raw = query(
        "SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE();"
    )
    if not isinstance(tables_raw, str):
        raise TypeError("Invalid database schema response")
    tables = set(tables_raw.splitlines())
    artifact_tables = {
        "evaluations_evaluationartifact",
        "evaluations_evaluationartifactwriter",
        "evaluations_evaluationlegacyreportverification",
    }
    if artifact_tables & tables and not artifact_tables <= tables:
        raise ValueError("Incomplete artifact schema")
    rows = {
        kind: (
            _rows(query, sql)
            if kind not in {"writers", "artifacts", "certificates"} or artifact_tables <= tables
            else {}
        )
        for kind, sql in QUERIES.items()
    }
    runs = {_uuid(key): value for key, value in rows["runs"].items()}
    writers = {_uuid(key): value for key, value in rows["writers"].items()}
    artifacts = {(_uuid(row["run_id"]), row["name"]): row for row in rows["artifacts"].values()}
    certificates = {_uuid(key): value for key, value in rows["certificates"].items()}
    if (
        len(runs) != len(rows["runs"])
        or len(writers) != len(rows["writers"])
        or len(artifacts) != len(rows["artifacts"])
    ):
        raise ValueError("Duplicate normalized identity")

    def artifact(run_id, name):
        row = artifacts.get((run_id, name))
        if row is not None:
            return _data(row)
        if run_id in writers:
            raise FileNotFoundError("Missing DB-owned artifact")
        row = result_entries.get(run_id + "/" + name)
        if not isinstance(row, dict) or row.get("kind") != "file":
            raise FileNotFoundError("Missing result artifact")
        return _data(row)

    missing = {
        "result_missing": [],
        "result_invalid": [],
        "prefect_missing": [],
        "prefect_invalid": [],
        "prefect_unverified": [],
        "schedule": [],
        "reservation": [],
    }
    shared_reviews = {}
    result_hashes = {}
    for run_id, run in runs.items():
        if run["flow_id"] is not None:
            flow = prefect.get(_uuid(run["flow_id"]))
            if flow is None:
                if shared_copy is None:
                    missing["prefect_unverified"].append(run_id)
                else:
                    try:
                        database_entries = (
                            shared_database_entries(
                                query, run, artifacts, writers, certificates, result_entries
                            )
                            if artifact_tables <= tables
                            else None
                        )
                        copy = shared_copy(
                            run, result_entries if database_entries is None else database_entries
                        )
                    except (ValueError, KeyError, TypeError):
                        missing["prefect_unverified"].append(run_id)
                    else:
                        if copy is None:
                            missing["prefect_missing"].append(run_id)
                        else:
                            shared_reviews[run_id] = copy
            elif (
                flow["request_id"] != run_id
                or not flow["deployment_exists"]
                or (
                    run["status"] == "COMPLETED"
                    and (flow["state"] != "COMPLETED" or "COMPLETED" not in flow["states"])
                )
            ):
                missing["prefect_invalid"].append(run_id)
        elif run["status"] == "COMPLETED":
            missing["prefect_missing"].append(run_id)
        if run["status"] != "COMPLETED":
            continue
        try:
            request_raw = artifact(run_id, "request.json")
            manifest_raw = artifact(run_id, "evaluation/manifest.json")
            manifest = json.loads(manifest_raw)
            stored_report = manifest.get("report_format") == "evaluation-run-comparison-v1"
            if stored_report:
                from infrastructure.backup.scripts.ops_state_links import stored_comparison

                if run_id not in writers:
                    raise ValueError("Missing evaluation writer for stored comparison")
                comparison, raw = stored_comparison(query, run_id, manifest)
            else:
                raw = artifact(run_id, "evaluation/comparison.json")
                comparison = json.loads(raw)
            result_hashes[run_id] = [
                hashlib.sha256(x).hexdigest() for x in (request_raw, manifest_raw, raw)
            ]
            request = json.loads(request_raw)
            if manifest.get("report_format") == "comparison-json-v1":
                if manifest.get("report") != "comparison.json":
                    raise ValueError("Invalid report format")
            elif "report_format" not in manifest:
                expected_report = manifest["artifact_sha256"]["report.html"]
                certificate = certificates.get(run_id)
                if certificate:
                    if (
                        certificate["manifest_sha256"] != hashlib.sha256(manifest_raw).hexdigest()
                        or certificate["report_sha256"] != expected_report
                    ):
                        raise ValueError("Invalid migrated report proof")
                else:
                    report = result_entries.get(run_id + "/evaluation/report.html")
                    if not isinstance(report, dict) or report.get("kind") != "file":
                        raise FileNotFoundError("Missing legacy report")
                    verified_hash = (
                        report.get("sha256")
                        if report.get("stream_verified") is True
                        and type(report.get("size")) is int
                        and 0 <= report["size"] <= 8 * 1024 * 1024
                        else hashlib.sha256(_data(report)).hexdigest()
                    )
                    if verified_hash != expected_report:
                        raise ValueError("Invalid legacy report")
                    result_hashes[run_id].append(expected_report)
            elif not stored_report:
                raise ValueError("Unsupported report format")
            if (
                request["request_id"] != run_id
                or request["prefect_flow_run_id"] != _uuid(run["flow_id"])
                or request["dataset_id"] != run["dataset_id"]
                or request["execution_mode"] != run["mode"]
                or request["execution_spec_sha256"] != run["spec_sha256"]
                or manifest["status"] != "completed"
                or manifest["execution_spec_sha256"] != run["spec_sha256"]
                or manifest["evaluation_run_id"] != run["evaluation_id"]
                or comparison["evaluation_run_id"] != run["evaluation_id"]
                or comparison["current"] != run["summary"]
                or comparison["current"].get("completed") is not True
                or (
                    not stored_report
                    and (
                        comparison.get("schema_version") == 2
                        or manifest.get("report_format") == "comparison-json-v1"
                    )
                    and manifest["artifact_sha256"].get("comparison.json")
                    != hashlib.sha256(raw).hexdigest()
                )
                or (
                    comparison.get("schema_version") != 2
                    and (
                        "schema_version" in comparison
                        or "candidate_capture_id" in request
                        or "reference_capture_id" in request
                        or "comparison.json" in manifest["artifact_sha256"]
                        or (
                            run["dataset_id"],
                            run.get("candidate_id"),
                            run.get("reference_id"),
                        )
                        != ("target-coverage-20260907-v1",) * 3
                    )
                )
            ):
                raise ValueError("Result link differs")
        except FileNotFoundError:
            missing["result_missing"].append(run_id)
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            missing["result_invalid"].append(run_id)

    schedule_ids = {_uuid(key) for key in rows["schedules"]}
    for key, row in rows["occurrences"].items():
        if _uuid(row["schedule_id"]) not in schedule_ids or (
            row["run_id"] is not None and _uuid(row["run_id"]) not in runs
        ):
            missing["schedule"].append(_uuid(key))
    for key in rows["reservations"]:
        if _uuid(key) not in runs:
            missing["reservation"].append(_uuid(key))
    for row in rows["artifacts"].values():
        row.pop("data", None)
    return {
        "records": rows,
        "result_hashes": result_hashes,
        "prefect": prefect,
        "shared_reviews": shared_reviews,
        "artifact_schema": bool(artifact_tables <= tables),
        "missing": {key: sorted(value) for key, value in missing.items()},
    }


def compare_links(source, restored):
    """Report identical source defects; reject new loss or any changed state."""
    if source != restored:
        raise ValueError("Restored maintenance links or states differ")
    return {
        "original_defects": {key: len(value) for key, value in source["missing"].items()},
        "records": {key: len(value) for key, value in source["records"].items()},
        "prefect_flows": len(source["prefect"]),
    }


def verified_shared_copy(run, entries):
    """Verify a known seed using source-stream HTML hashes, never source HTML bytes."""
    from uuid import UUID

    from infrastructure.backup.scripts.ops_state_links import SEED, shared_review_copy

    seed = json.loads(SEED.read_bytes())
    if run.get("requester_username") != seed["reviewer"] or run.get("requester_active") != 0:
        return None
    request = str(UUID(run["id"]))
    merged = dict(entries)
    for item in seed["artifacts"]:
        if item["path"] != request + "/evaluation/report.html":
            continue
        source = entries.get(item["path"])
        if (
            not isinstance(source, dict)
            or source.get("kind") != "file"
            or source.get("stream_verified") is not True
            or source.get("sha256") != item["sha256"]
            or source.get("size") != item["size"]
        ):
            return None
        data = trusted_seed_artifact(SEED.parent, item)
        merged[item["path"]] = {
            **source,
            "data": base64.b64encode(data).decode("ascii"),
        }
    return shared_review_copy(run, merged)
