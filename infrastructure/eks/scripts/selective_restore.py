"""Compare a verified PITR copy with live data. Insert only explicitly reviewed notices."""
import hashlib
import json
import os
import re
import unicodedata


PROVIDERS = {"BIZINFO", "KSTARTUP", "MSIT", "CNTRADE_NOTICE"}
COLUMNS = (
    "id", "source_code", "source_program_id", "title", "organization", "summary", "categories",
    "regions", "target_description", "application_period_raw", "application_start_date",
    "application_end_date", "source_url", "source_sort_timestamp", "content_hash", "startup_details",
    "is_source_present", "first_seen_at", "last_seen_at", "application_method", "application_url",
    "application_route_type", "contact_department", "contact_phone_number", "contact_text",
    "preference_description", "supervising_institution_type",
)
# Preserve SQL NULL vs JSON null, UTF-8 text and all six fractional digits across sessions.
FIELDS = ", ".join(f"CAST({name} AS CHAR CHARACTER SET utf8mb4)" for name in COLUMNS)
IDENTITY = "source_code = ? AND source_program_id = ?"
INSERT = f"INSERT INTO support_program ({', '.join(COLUMNS)}) VALUES ({', '.join('?' for _ in COLUMNS)})"
PAGE_SIZE = 100
# The databases are on different servers. Send just a batch of keys to live MySQL
# so the same unique-index collation used at INSERT also detects case variants.
MISSING_IDS = """
SELECT candidate.id
FROM JSON_TABLE(?, '$[*]' COLUMNS (
    id BIGINT UNSIGNED PATH '$[0]',
    source_code VARCHAR(64) PATH '$[1]',
    source_program_id VARCHAR(255) PATH '$[2]'
)) AS candidate
WHERE NOT EXISTS (SELECT 1 FROM support_program p WHERE p.id = candidate.id)
  AND NOT EXISTS (SELECT 1 FROM support_program p
                  WHERE p.source_code = candidate.source_code
                    AND p.source_program_id = candidate.source_program_id)
"""


def keys(selection):
    if not isinstance(selection, list) or not 1 <= len(selection) <= 100:
        raise ValueError("Select 1 to 100 explicit notices")
    result = []
    for item in selection:
        code, _, identifier = item.partition(":")
        if (code not in PROVIDERS or not 1 <= len(identifier) <= 255 or identifier != identifier.strip()
                or identifier == "*" or any(unicodedata.category(c).startswith("C") for c in identifier)):
            raise ValueError("Expected a canonical SOURCE_CODE:source_program_id")
        result.append((code, identifier))
    if len(set(result)) != len(result):
        raise ValueError("Duplicate notice")
    return sorted(result)


def request_keys(selection, approval, list_after, transaction=False):
    if list_after is not None:
        if selection is not None or approval is not None or transaction:
            raise ValueError("Cannot combine candidate listing with selection or approval")
        if not 0 <= list_after < 2**64:
            raise ValueError("Invalid candidate cursor")
        return None
    if approval is not None and not re.fullmatch("[a-f0-9]{64}", approval):
        raise ValueError("Use the exact PLAN from a successful preview")
    if transaction:
        if selection is not None:
            raise ValueError("Cannot combine transaction and explicit notices")
        return None
    return keys(selection)


def one(db, query, *params):
    row = db.run_sql(query, list(params)).fetch_one()
    return list(row) if row is not None else None


def definition(db, transaction=False):
    # Keep a metadata lock on the inspected table until the transaction finishes.
    db.run_sql("SELECT id FROM support_program LIMIT 0").fetch_all()
    ddl = one(db, "SHOW CREATE TABLE support_program")[1]
    # Core added startup_details in V7. Catalog has it in V1, in a different position.
    columns = [row[0] for row in db.run_sql("SHOW COLUMNS FROM support_program").fetch_all()]
    if set(columns) != set(COLUMNS) or (transaction and tuple(columns[:3]) != COLUMNS[:3]):
        raise ValueError("Unexpected support_program columns")
    if ("ENGINE=InnoDB" not in ddl
            or "PRIMARY KEY (`id`)" not in ddl
            or "UNIQUE KEY `uq_support_program_source_identity` (`source_code`,`source_program_id`)" not in ddl
            or one(db, "SELECT 1 FROM information_schema.triggers WHERE trigger_schema = DATABASE() "
                       "AND event_object_table = 'support_program' LIMIT 1")):
        raise ValueError("Unsupported support_program schema or trigger")
    return re.sub(r" AUTO_INCREMENT=\d+\b", "", ddl)


def publication(db, schema, code, lock):
    if schema == "govbiz_catalog":
        version = one(db, "SELECT catalog_id, revision FROM catalog_instance CROSS JOIN catalog_source_revision "
                          "WHERE singleton_id=1 AND source_code=?" + lock, code)
        if version is None:
            raise ValueError("Missing Catalog identity")
    else:
        version = one(db, "SELECT catalog_id, revision, published_generation, programs_hash "
                          "FROM catalog_projection_checkpoint WHERE source_code=?" + lock, code)
    status = one(db, "SELECT published_generation, published_catalog_fingerprint, published_program_count "
                     "FROM support_program_sync_status WHERE source_code=?" + lock, code)
    return [version, status]


def program(db, key):
    row = one(db, f"SELECT {FIELDS} FROM support_program WHERE {IDENTITY}", *key)
    return dict(zip(COLUMNS, row)) if row else None


def validate(fields, key):
    if fields is None or (fields["source_code"], fields["source_program_id"]) != key:
        raise ValueError("invalid recovery row: missing or non-exact key")
    if (int(fields["id"]) <= 0 or fields["is_source_present"] != "1" or not fields["title"].strip()
            or not fields["source_url"].strip() or fields["last_seen_at"] < fields["first_seen_at"]):
        raise ValueError("invalid recovery row: inactive or inconsistent notice")
    for field in ("categories", "regions"):
        values = json.loads(fields[field])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("invalid recovery row: malformed notice list")


def verify_boundary(copy, live, stop):
    origin, number = stop.split(":")
    following = f"{origin}:{int(number) + 1}"
    copy_id, until, after = one(copy, "SELECT @@server_uuid, GTID_SUBSET(?,@@gtid_executed), "
                                    "GTID_SUBSET(?,@@gtid_executed)", stop, following)
    live_id, includes_both = one(live, "SELECT @@server_uuid, GTID_SUBSET(?,@@gtid_executed)",
                                 f"{stop}-{int(number) + 1}")
    if copy_id == live_id or origin != live_id or not until or after or not includes_both:
        raise ValueError("Wrong instance or GTID boundary")
    return copy_id, live_id


def transaction_keys(copy, deletion, stop):
    origin, number = stop.split(":")
    if deletion["previous"] != stop or deletion["gtid"] != f"{origin}:{int(number) + 1}":
        raise ValueError("Deletion does not match restored GTID")
    # The isolated instance only stores internal IDs. Match all three identity
    # fields against the original row images, including their case and provider.
    records = [list(row) for row in copy.run_sql(
        "SELECT d.id, p.source_code, p.source_program_id FROM govbiz_recovery.deleted_programs d "
        "LEFT JOIN support_program p ON p.id = d.id ORDER BY d.id"
    ).fetch_all()]
    if (not records or len(records) != deletion["rows"]
            or hashlib.sha256(json.dumps(records).encode()).hexdigest() != deletion["keys_sha256"]):
        raise ValueError("Restored notice identities differ from the selected deletion")
    result = {}
    for internal_id, code, identifier in records:
        key, = keys([f"{code}:{identifier}"])
        if key != (code, identifier) or key in result or internal_id <= 0:
            raise ValueError("Ambiguous notice in the selected deletion")
        result[key] = internal_id
    return result


def list_candidates(copy, live, schema, after_id):
    eligible = {}
    candidates = []
    while len(candidates) <= PAGE_SIZE:
        batch = copy.run_sql(
            "SELECT id, source_code, source_program_id FROM support_program "
            "WHERE id > ? AND is_source_present = 1 ORDER BY id LIMIT 256", [after_id]
        ).fetch_all()
        if not batch:
            break
        after_id = batch[-1][0]
        payload = json.dumps([list(row) for row in batch])
        missing = {row[0] for row in live.run_sql(MISSING_IDS, [payload]).fetch_all()}
        for number, code, identifier in batch:
            if number not in missing:
                continue
            label = f"{code}:{identifier}"
            try:
                keys([label])
                row = program(copy, (code, identifier))
                validate(row, (code, identifier))
            except ValueError:
                print(f"SKIPPED id={number} invalid recovery row")
                continue
            if code not in eligible:
                eligible[code] = publication(copy, schema, code, "") == publication(live, schema, code, "")
                if not eligible[code]:
                    print(f"SKIPPED {code} publication changed; reconcile with the provider")
            if not eligible[code]:
                continue
            candidates.append({"program": label, "id": number, "title": row["title"],
                               "last_seen_at": row["last_seen_at"]})
            if len(candidates) > PAGE_SIZE:
                break
    for item in candidates[:PAGE_SIZE]:
        print("CANDIDATE " + json.dumps(item, ensure_ascii=False))
    if len(candidates) > PAGE_SIZE:
        print(f"Next page: --list-candidates {candidates[PAGE_SIZE - 1]['id']}")
    print(f"CANDIDATES {min(len(candidates), PAGE_SIZE)} {schema}")


def recover(copy, live, schema, stop, selection, approval, list_after=None, deletion=None):
    batch = deletion is not None
    selected = request_keys(selection, approval, list_after, batch)
    if schema not in ("govbiz_core", "govbiz_catalog"):
        raise ValueError("Unsupported service")
    for db in (copy, live):
        db.run_sql("USE " + schema)
        db.run_sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        db.run_sql("SET SESSION innodb_lock_wait_timeout=5")
    copy.run_sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    live.run_sql("START TRANSACTION" if approval else "START TRANSACTION READ ONLY")
    try:
        copy_id, live_id = verify_boundary(copy, live, stop)
        ddl = definition(copy, batch)
        if ddl != definition(live):
            raise ValueError("Schema mismatch")
        if list_after is not None:
            print(f"\nRead-only comparison {schema} at {stop}")
            list_candidates(copy, live, schema, list_after)
            live.run_sql("ROLLBACK")
            return
        lock = " FOR UPDATE" if approval else ""
        versions = {}
        rows = []
        existing = []
        if batch:
            internal_ids = transaction_keys(copy, deletion, stop)
            selected = sorted(internal_ids)
        for key in selected:
            code = key[0]
            if code not in versions:
                versions[code] = publication(copy, schema, code, "")
                if versions[code] != publication(live, schema, code, lock):
                    raise ValueError("Publication changed; reconcile the provider before recovery")
            row = program(copy, key)
            validate(row, key)
            if batch and int(row["id"]) != internal_ids[key]:
                raise ValueError("Restored notice ID changed")
            current = one(live, f"SELECT id, source_code, source_program_id FROM support_program "
                                f"WHERE {IDENTITY}" + lock, *key)
            by_id = one(live, "SELECT id FROM support_program WHERE id=?" + lock, row["id"])
            if batch and current and tuple(current[1:]) == key and (not by_id or by_id[0] == current[0]):
                existing.append(current)
                continue
            if current or by_id:
                raise ValueError(f"identity conflict: existing notice or reused primary key at id={row['id']}")
            rows.append(row)

        reviewed = [schema, copy_id, live_id, stop, ddl, versions, rows]
        if batch:
            reviewed.extend([deletion, existing])
            print(f"\nBATCH {deletion['gtid']} total={deletion['rows']} missing={len(rows)} existing={len(existing)}")
        digest = hashlib.sha256(json.dumps(reviewed, ensure_ascii=False).encode()).hexdigest()
        if not approval:
            live.run_sql("ROLLBACK")
            print(f"\nPreview {schema} at {stop}")
            for internal_id, code, identifier in existing:
                print(f"Existing {code}:{identifier} id={internal_id}")
            for row in rows:
                title = " title=" + json.dumps(row["title"], ensure_ascii=False) if batch else ""
                print(f"Missing {row['source_code']}:{row['source_program_id']} "
                      f"id={row['id']} last_seen_at={row['last_seen_at']}{title}")
            print("PLAN " + digest if rows else "NO_CHANGES " + schema)
            return
        if not rows or approval != digest:
            raise ValueError("plan changed; preview again")
        for row in rows:
            live.run_sql(INSERT, [row[name] for name in COLUMNS])
        for row in rows:
            key = row["source_code"], row["source_program_id"]
            if program(live, key) != row:
                raise ValueError("Stored notice differs from the reviewed row")
        live.run_sql("COMMIT")
        print(f"\nRESTORED {len(rows)} {schema} {digest}")
    except Exception:
        live.run_sql("ROLLBACK")
        raise
    finally:
        copy.run_sql("ROLLBACK")


def main():
    from mysqlsh import globals, mysql

    env = os.environ
    live = mysql.get_session({"host": env["TARGET_HOST"], "port": 3306, "ssl-mode": "REQUIRED",
                              "user": env["SCHEMA"], "password": env["MYSQL_PASSWORD"]})
    try:
        recover(globals.session, live, env["SCHEMA"], env["STOP_AFTER"],
                json.loads(env.get("PROGRAM_KEYS", "null")), env.get("APPLY_PLAN") or None,
                int(env["LIST_AFTER_ID"]) if "LIST_AFTER_ID" in env else None,
                json.loads(env["SELECTED_DELETION"]) if "SELECTED_DELETION" in env else None)
    finally:
        live.close()


if __name__ == "__main__":
    main()
