"""Match completed restored Ops rows to their archived requests and result files."""

import base64
import gzip
import hashlib
import json
import re
from pathlib import Path
from uuid import UUID

if __package__:
    from infrastructure.backup.scripts import ops_db_snapshot as database
else:  # Standalone probe injected into an isolated container.
    import ops_db_snapshot as database

# These columns exist in the legacy 0017 schema as well as the current schema.
COMPLETED = """
SELECT JSON_OBJECT(
  'id', r.id, 'flow_id', prefect_flow_run_id, 'evaluation_run_id', evaluation_run_id,
  'dataset_id', dataset_id, 'execution_mode', execution_mode,
  'execution_spec', execution_spec, 'execution_spec_sha256', execution_spec_sha256,
  'summary', summary, 'requester_username', u.username, 'requester_active', u.is_active
) FROM evaluations_evaluationrun r LEFT JOIN auth_user u ON u.id=r.requested_by_id
WHERE status='COMPLETED' ORDER BY r.id LIMIT 10001;
"""

SEED = (
    Path(__file__).resolve().parents[3]
    / "backend/ops-service/apps/evaluations/seed/official-v3/seed.json"
)

IMPORT_PROOF_TABLE = "evaluations_evaluationartifactimportproof"
ARTIFACT_TABLES = {
    "evaluations_evaluationartifact",
    "evaluations_evaluationartifactwriter",
    "evaluations_evaluationlegacyreportverification",
}


def check_database_artifacts(command):
    """Check every restored BLOB, including orphan runs and usage receipts."""
    tables = set(database.query(command, database.TABLES).splitlines())
    present = ARTIFACT_TABLES & tables
    if not present:
        if IMPORT_PROOF_TABLE in tables:
            raise ValueError("Incomplete evaluation artifact schema")
        return False
    if present != ARTIFACT_TABLES:
        raise ValueError("Incomplete evaluation artifact schema")
    invalid = database.query(
        command,
        "SELECT COUNT(*) FROM evaluations_evaluationartifact WHERE "
        "byte_size <> OCTET_LENGTH(content) OR BINARY sha256 <> BINARY SHA2(content, 256) "
        "OR byte_size > 8388608 OR version < 1;",
    )
    if invalid != "0":
        raise ValueError("Restored evaluation artifact integrity differs")
    invalid_proofs = database.query(
        command,
        "SELECT COUNT(*) FROM evaluations_evaluationlegacyreportverification c "
        "LEFT JOIN evaluations_evaluationartifact a "
        "ON a.run_id=c.run_id AND a.name='evaluation/manifest.json' "
        "LEFT JOIN evaluations_evaluationrun r ON r.id=c.run_id "
        "WHERE a.id IS NULL OR r.id IS NULL "
        "OR BINARY c.manifest_sha256<>BINARY SHA2(a.content,256) "
        "OR BINARY COALESCE(JSON_UNQUOTE(JSON_EXTRACT(CONVERT(a.content USING utf8mb4), "
        "'$.artifact_sha256.\"report.html\"')), '')<>BINARY c.report_sha256 "
        "OR NOT REGEXP_LIKE(c.report_sha256, '^[a-f0-9]{64}$', 'c');",
    )
    if invalid_proofs != "0":
        raise ValueError("Restored legacy report verification differs")
    # A completed migration census protects orphan/partial data even while
    # other files remain on the result volume.
    check_import_inventory(command, tables=tables)
    return True


def check_import_inventory(command, *, required=False, tables=None):
    """Authenticate every byte referenced by a completed migration census."""
    if tables is None:
        tables = set(database.query(command, database.TABLES).splitlines())
    if not ARTIFACT_TABLES <= tables or IMPORT_PROOF_TABLE not in tables:
        if required:
            raise ValueError("Empty result volume requires an explicit migration proof")
        return False
    proof_raw = database.query(
        command,
        "SELECT JSON_OBJECT('complete', complete, 'inventory', inventory, "
        "'sha256', inventory_sha256) FROM evaluations_evaluationartifactimportproof WHERE id=1;",
    )
    if not proof_raw:
        if required:
            raise ValueError("Missing result migration proof")
        return False
    if "\n" in proof_raw:
        raise ValueError("Invalid result migration proof")
    proof = json.loads(proof_raw)
    if not isinstance(proof, dict) or type(proof.get("complete")) is not int:
        raise ValueError("Invalid result migration proof")
    if proof["complete"] == 0:
        if required:
            raise ValueError("Result migration proof is incomplete")
        return False
    inventory = proof.get("inventory")
    if proof["complete"] != 1 or not isinstance(inventory, list) or len(inventory) > 10000:
        raise ValueError("Result migration proof is incomplete")
    canonical = json.dumps(
        inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    if hashlib.sha256(canonical).hexdigest() != proof.get("sha256"):
        raise ValueError("Result migration proof differs")
    seen = set()
    for item in inventory:
        if not isinstance(item, dict) or set(item) != {"run_id", "name", "sha256", "byte_size"}:
            raise ValueError("Invalid result migration inventory")
        run, name = item["run_id"], item["name"]
        if (
            not isinstance(run, str)
            or not re.fullmatch(r"[a-f0-9]{32}", run)
            or not isinstance(name, str)
            or not name
            or len(name) > 255
            or name.startswith("/")
            or "\\" in name
            or any(part in {"", ".", ".."} for part in name.split("/"))
            or not isinstance(item["sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
            or type(item["byte_size"]) is not int
            or not 0 <= item["byte_size"] <= 8388608
            or (run, name) in seen
        ):
            raise ValueError("Invalid result migration inventory item")
        seen.add((run, name))
    unmatched = database.query(
        command,
        "SELECT COUNT(*) FROM evaluations_evaluationartifactimportproof p "
        "JOIN JSON_TABLE(p.inventory, '$[*]' COLUMNS ("
        "run_id VARCHAR(32) PATH '$.run_id', name VARCHAR(255) PATH '$.name', "
        "sha256 VARCHAR(64) PATH '$.sha256', byte_size BIGINT PATH '$.byte_size')) j "
        "LEFT JOIN evaluations_evaluationartifact a ON BINARY a.run_id=BINARY j.run_id "
        "AND BINARY a.name=BINARY j.name WHERE p.id=1 AND "
        "(a.id IS NULL OR BINARY a.sha256<>BINARY j.sha256 OR a.byte_size<>j.byte_size);",
    )
    if unmatched != "0":
        raise ValueError("Migrated artifact is missing or differs")
    return True


def check_empty_results_proof(command):
    """Never treat a lost result volume as a successfully migrated empty one."""
    check_import_inventory(command, required=True)
    if (
        database.query(
            command,
            "SELECT COUNT(*) FROM evaluations_evaluationartifactwriter WHERE journal_synced=0;",
        )
        != "0"
    ):
        raise ValueError("An evaluation journal has not been synchronized")


def database_artifacts(command, run_id):
    """Read only fixed names for a canonical run from the disposable restore."""
    identifier = UUID(run_id).hex
    raw = database.query(
        command,
        "SELECT JSON_OBJECT('name', name, 'size', byte_size, 'sha256', sha256, "
        "'data', TO_BASE64(content)) FROM evaluations_evaluationartifact "
        f"WHERE run_id='{identifier}' AND name IN ("
        "'request.json', 'evaluation/manifest.json', 'evaluation/comparison.json', "
        "'evaluation/results.json', 'evaluation/evidently.json', 'capture/capture.json', "
        "'reference-capture.json') ORDER BY name;",
    )
    records = {}
    for line in raw.splitlines():
        row = json.loads(line)
        name = row["name"]
        content = base64.b64decode("".join(row["data"].splitlines()), validate=True)
        if (
            name in records
            or type(row["size"]) is not int
            or len(content) != row["size"]
            or len(content) > 8 * 1024 * 1024
            or hashlib.sha256(content).hexdigest() != row["sha256"]
        ):
            raise ValueError("Restored database artifact differs")
        records[name] = content
    writer = database.query(
        command,
        f"SELECT COUNT(*) FROM evaluations_evaluationartifactwriter WHERE run_id='{identifier}';",
    )
    if writer not in {"0", "1"}:
        raise ValueError("Invalid database artifact writer")
    certificate = database.query(
        command,
        "SELECT JSON_OBJECT('manifest_sha256', manifest_sha256, 'report_sha256', report_sha256) "
        "FROM evaluations_evaluationlegacyreportverification "
        f"WHERE run_id='{identifier}';",
    )
    return records, writer == "1", json.loads(certificate) if certificate else None


def receipt_ledger(command):
    """Read settled/corrected call identities from the already restored MySQL only."""
    tables = set(database.query(command, database.TABLES).splitlines())
    call_table = "evaluations_evaluationbudgetcall"
    correction_table = "evaluations_evaluationusagecorrection"
    if call_table not in tables:
        if correction_table in tables:
            raise ValueError("Incomplete usage correction schema")
        return {}
    if correction_table in tables:
        correction_fields = (
            "'correction_sha256', u.evidence_sha256, 'correction_raw', TO_BASE64(u.evidence_raw)"
        )
        correction_join = " LEFT JOIN evaluations_evaluationusagecorrection u ON u.call_id=c.id"
    else:
        correction_fields = "'correction_sha256', NULL, 'correction_raw', NULL"
        correction_join = ""
    raw = database.query(
        command,
        "SELECT JSON_OBJECT('run_id', c.reservation_id, 'sequence', c.sequence, "
        "'settled', IF(c.settled_at IS NULL, 0, 1), "
        + correction_fields
        + ") FROM evaluations_evaluationbudgetcall c"
        + correction_join
        + " ORDER BY c.reservation_id, c.sequence LIMIT 100001;",
    )
    lines = raw.splitlines()
    if len(lines) > 100000:
        raise ValueError("Too many usage ledger entries")
    result = {}
    for line in lines:
        row = json.loads(line)
        run_id = str(UUID(row["run_id"]))
        sequence = row["sequence"]
        settled = row["settled"]
        if (
            type(sequence) is not int
            or not 0 <= sequence <= 511
            or type(settled) is not int
            or settled not in (0, 1)
        ):
            raise ValueError("Invalid usage ledger entry")
        key = (run_id, sequence)
        if key in result:
            raise ValueError("Duplicate usage ledger identity")
        correction_hash, correction_raw = row["correction_sha256"], row["correction_raw"]
        if (correction_hash is None) != (correction_raw is None):
            raise ValueError("Incomplete usage correction")
        if correction_hash is not None:
            if (
                settled
                or not isinstance(correction_raw, str)
                or not isinstance(correction_hash, str)
                or not re.fullmatch(r"[a-f0-9]{64}", correction_hash)
            ):
                raise ValueError("Invalid usage correction")
            decoded = base64.b64decode("".join(correction_raw.splitlines()), validate=True)
            if len(decoded) > 8192 or hashlib.sha256(decoded).hexdigest() != correction_hash:
                raise ValueError("Usage correction evidence differs")
            result[key] = {"state": "corrected", "sha256": correction_hash, "raw": decoded}
        else:
            result[key] = {"state": "settled" if settled else "unsettled"}
    return result


def database_receipts(command):
    """Build the existing signed-receipt verifier input from restored DB bytes."""
    raw = database.query(
        command,
        "SELECT JSON_OBJECT('run_id', run_id, 'name', name, 'size', byte_size, "
        "'data', TO_BASE64(content)) FROM evaluations_evaluationartifact "
        "WHERE name LIKE 'capture/usage-%' AND name <> 'capture/usage-summary.json';",
    )
    result = {}
    for line in raw.splitlines():
        row = json.loads(line)
        name = str(UUID(row["run_id"])) + "/" + row["name"]
        content = base64.b64decode("".join(row["data"].splitlines()), validate=True)
        if name in result or len(content) != row["size"]:
            raise ValueError("Restored database receipt differs")
        result[name] = {
            "kind": "file",
            "size": len(content),
            "data": base64.b64encode(content).decode(),
        }
    return result


def database_seed_entries(row, entries, db_files, report_hash, certificate):
    """Authenticate migrated shared-review seed artifacts without requiring old files."""
    seed = json.loads(SEED.read_bytes())
    if row.get("requester_username") != seed["reviewer"] or row.get("requester_active") != 0:
        return entries
    request = str(UUID(row["id"]))
    if not any(
        item["pk"] == request
        for item in seed["records"]
        if item["model"] == "evaluations.evaluationrun"
    ):
        return entries
    merged = dict(entries)
    for item in seed["artifacts"]:
        if not item["path"].startswith(request + "/"):
            continue
        name = item["path"].split("/", 1)[1]
        if name == "evaluation/report.html" and certificate:
            if report_hash != item["sha256"]:
                raise ValueError("Shared seed report differs")
            source = SEED.parent / item["file"]
            content = (
                gzip.decompress(source.read_bytes())
                if source.suffix == ".gz"
                else source.read_bytes()
            )
        else:
            if name not in db_files:
                raise ValueError("Shared seed database artifact is missing")
            content = db_files[name]
        merged[item["path"]] = {
            "kind": "file",
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "data": base64.b64encode(content).decode(),
        }
    return merged


def shared_review_copy(row, entries):
    """Recognize only the repository's exact, inactive-attributed review copies.

    A missing Prefect run alone is never evidence of an import. The checked-in
    seed excludes Prefect history; authenticate every declared artifact and the
    execution identity before marking that specific external-history scope.
    """
    raw = SEED.read_bytes()
    seed = json.loads(raw)
    version = seed.get("schema_version")
    if type(version) is not int or version not in {2, 3}:
        raise ValueError("Unsupported shared review seed")
    if row.get("requester_username") != seed["reviewer"] or row.get("requester_active") != 0:
        return None
    request = str(UUID(row["id"]))
    records = [
        item["fields"]
        for item in seed["records"]
        if item["model"] == "evaluations.evaluationrun" and item["pk"] == request
    ]
    if not records:
        return None
    if len(records) != 1:
        raise ValueError("Repeated shared review identity")
    fields = records[0]
    if (
        fields["status"] != "COMPLETED"
        or str(UUID(fields["prefect_flow_run_id"])) != str(UUID(row["flow_id"]))
        or any(
            fields[key] != row[key]
            for key in (
                "evaluation_run_id",
                "dataset_id",
                "execution_mode",
                "execution_spec",
                "execution_spec_sha256",
                "summary",
            )
        )
    ):
        raise ValueError("Shared review execution differs from its source seed")
    artifacts = [item for item in seed["artifacts"] if item["path"].startswith(request + "/")]
    names = {item["path"] for item in artifacts}
    required = {
        request + "/" + name
        for name in (
            "request.json",
            "evaluation/manifest.json",
            "evaluation/comparison.json",
            "evaluation/results.json",
            "evaluation/evidently.json",
        )
    }
    if version == 2:
        required.add(request + "/evaluation/report.html")
    else:
        if fields["execution_mode"] == "live":
            required.add(request + "/capture/capture.json")
        if fields.get("reference_config"):
            required.add(request + "/reference-capture.json")
    if (
        len(names) != len(artifacts)
        or not required.issubset(names)
        or (version == 3 and names != required)
    ):
        raise ValueError("Incomplete shared review artifact manifest")
    for item in artifacts:
        archived = entries[item["path"]]
        content = base64.b64decode(archived["data"], validate=True)
        if (
            archived["kind"] != "file"
            or archived["size"] != len(content)
            or len(content) != item["size"]
            or archived["sha256"] != item["sha256"]
            or hashlib.sha256(content).hexdigest() != item["sha256"]
        ):
            raise ValueError("Shared review artifact differs from its source seed")
    copy = {
        "seed_id": seed["seed_id"],
        "seed_sha256": hashlib.sha256(raw).hexdigest(),
        "artifacts_verified": len(artifacts),
    }
    if version == 3:
        proofs = seed.get("legacy_reports")
        run_ids = [
            item["pk"] for item in seed["records"] if item["model"] == "evaluations.evaluationrun"
        ]
        if (
            not isinstance(proofs, list)
            or len(run_ids) != len(set(run_ids))
            or len(proofs) != len(run_ids)
            or any(
                not isinstance(proof, dict)
                or set(proof) != {"run_id", "manifest_sha256", "report_sha256"}
                for proof in proofs
            )
            or {proof["run_id"] for proof in proofs} != set(run_ids)
        ):
            raise ValueError("Invalid shared review legacy report proofs")
        proof = next(item for item in proofs if item["run_id"] == request)
        manifest_raw = base64.b64decode(
            entries[request + "/evaluation/manifest.json"]["data"], validate=True
        )
        manifest = json.loads(manifest_raw)
        hashes = manifest.get("artifact_sha256")
        if (
            not isinstance(hashes, dict)
            or manifest.get("status") != "completed"
            or proof["manifest_sha256"] != hashlib.sha256(manifest_raw).hexdigest()
            or not isinstance(proof["report_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", proof["report_sha256"])
            or proof["report_sha256"] != hashes.get("report.html")
        ):
            raise ValueError("Invalid shared review legacy report proof")
        copy["legacy_report_proof"] = {
            "manifest_sha256": proof["manifest_sha256"],
            "report_sha256": proof["report_sha256"],
        }
    return copy


def stored_comparison(query, run_id, manifest):
    """Verify the run's JSON using the same canonical encoding as the worker."""
    identifier = UUID(run_id).hex
    value = json.loads(
        query(f"SELECT comparison FROM evaluations_evaluationrun WHERE id='{identifier}';")
    )
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 2
        or hashlib.sha256(raw).hexdigest() != manifest.get("comparison_sha256")
    ):
        raise ValueError("Stored evaluation comparison differs from its manifest")
    return value, raw


def completed_evidence(command, entries, *, database_schema=None, allow_empty=False):
    """Private in-memory evidence from the restored MySQL, never from caller IDs."""
    rows = [json.loads(line) for line in database.query(command, COMPLETED).splitlines()]
    if (not rows and not allow_empty) or len(rows) > 10000:
        raise ValueError("Require completed evaluations for linkage verification")
    expected = {}
    flows = set()
    if database_schema is None:
        database_schema = check_database_artifacts(command)

    def artifact(request, name):
        row = entries[request + "/" + name]
        if row["kind"] != "file" or not 0 < row["size"] <= 8 * 1024 * 1024:
            raise ValueError("Missing or oversized completed evaluation artifact")
        raw = base64.b64decode(row["data"], validate=True)
        if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError("Completed evaluation artifact integrity differs")
        return raw

    for row in rows:
        request, flow = str(UUID(row["id"])), str(UUID(row["flow_id"]))
        if request in expected or flow in flows:
            raise ValueError("Repeated completed evaluation identity")
        spec = row["execution_spec"]
        spec_hash = row["execution_spec_sha256"]
        evaluation = row["evaluation_run_id"]
        if (
            not isinstance(spec, dict)
            or not spec
            or hashlib.sha256(
                json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            != spec_hash
            or not isinstance(evaluation, str)
            or not re.fullmatch(r"[a-f0-9]{32}", evaluation)
        ):
            raise ValueError("Completed evaluation has no verifiable execution identity")
        db_files, db_owner, certificate = (
            database_artifacts(command, request) if database_schema else ({}, False, None)
        )
        use_db = bool(db_files) or db_owner

        def selected(name, use_db=use_db, db_files=db_files, request=request):
            if use_db:
                if name not in db_files:
                    raise ValueError("Missing DB-owned evaluation artifact")
                return db_files[name]
            return artifact(request, name)

        marker_raw = selected("request.json")
        marker = json.loads(marker_raw)
        manifest_raw = selected("evaluation/manifest.json")
        manifest = json.loads(manifest_raw)
        stored_report = manifest.get("report_format") == "evaluation-run-comparison-v1"
        if stored_report:
            if not db_owner:
                raise ValueError("Missing evaluation writer for stored comparison")
            comparison, raw = stored_comparison(
                lambda sql: database.query(command, sql), request, manifest
            )
        else:
            raw = selected("evaluation/comparison.json")
            comparison = json.loads(raw)
            if manifest["artifact_sha256"]["comparison.json"] != hashlib.sha256(raw).hexdigest():
                raise ValueError("Restored comparison artifact differs")
        report_hash = None
        if manifest.get("report_format") == "comparison-json-v1":
            if manifest.get("report") != "comparison.json":
                raise ValueError("Invalid JSON report format")
        elif "report_format" not in manifest:
            report_hash = manifest["artifact_sha256"]["report.html"]
            if not re.fullmatch(r"[a-f0-9]{64}", report_hash):
                raise ValueError("Invalid report digest")
            if certificate is not None:
                if certificate != {
                    "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
                    "report_sha256": report_hash,
                }:
                    raise ValueError("Legacy report verification differs")
            elif (
                hashlib.sha256(artifact(request, "evaluation/report.html")).hexdigest()
                != report_hash
            ):
                raise ValueError("Legacy report differs")
        elif not stored_report:
            raise ValueError("Unknown report format")
        if (
            marker["request_id"] != request
            or marker["prefect_flow_run_id"] != flow
            or marker["dataset_id"] != row["dataset_id"]
            or marker["execution_mode"] != row["execution_mode"]
            or marker["execution_spec"] != spec
            or marker["execution_spec_sha256"] != spec_hash
            or manifest["status"] != "completed"
            or manifest["execution_spec_sha256"] != spec_hash
            or manifest["evaluation_run_id"] != evaluation
            or comparison["evaluation_run_id"] != evaluation
            or comparison["current"]["completed"] is not True
            or comparison["current"] != row["summary"]
        ):
            raise ValueError("Restored DB and completed result artifacts do not match")
        if use_db:
            expected[request] = {
                "flow_id": flow,
                "result_store": "database",
                "request_sha256": hashlib.sha256(marker_raw).hexdigest(),
                "comparison_sha256": hashlib.sha256(raw).hexdigest(),
                "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
            }
        elif report_hash is None:
            expected[request] = {
                "flow_id": flow,
                "result_store": "filesystem-json",
                "comparison_sha256": hashlib.sha256(raw).hexdigest(),
                "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
            }
        else:
            expected[request] = {"flow_id": flow, "report_sha256": report_hash}
        seed_entries = (
            database_seed_entries(row, entries, db_files, report_hash, certificate)
            if use_db
            else entries
        )
        copy = shared_review_copy(row, seed_entries)
        if copy is not None:
            expected[request]["shared_review_copy"] = copy
        flows.add(flow)
    return expected
