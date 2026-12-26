#!/usr/bin/env bash
# Real MySQL 8.4 source and isolated restore targets. No host ports or AWS credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
worker="$PWD/../eks/scripts/selective_restore.py"
test -f "$worker"
id="govbiz-drill-$(openssl rand -hex 8)"
export MYSQL_ROOT_PASSWORD="$(openssl rand -hex 24)"
docker network create --internal "$id" >/dev/null
trap 'docker rm -fv "$id-source" "$id-target" "$id-first" "$id-manual" >/dev/null; docker volume rm "$id"; docker network rm "$id"' EXIT
docker volume create "$id" >/dev/null
shell_image=$(awk '/image: mysql:/{print $2}' reliability/base/cronjob.yaml)
server_image=mysql:8.4@$(awk '/digest:/{print $2}' charts/govbiz-mysql/environments/eks/core-mysql/values.yaml)
docker run --rm --network none -v "$id:/archive" --entrypoint chown "$shell_image" 999:999 /archive
for role in source target first manual; do
  docker run -d --name "$id-$role" --network "$id" -e MYSQL_ROOT_PASSWORD "$server_image" \
    --innodb-buffer-pool-size=67108864 --performance-schema=OFF --gtid-mode=ON --enforce-gtid-consistency=ON >/dev/null
done
sql() {
  docker exec -i "$id-$1" sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -h127.0.0.1 --default-character-set=utf8mb4 -BN' <<< "$2"
}
for role in source target first manual; do
  for i in {1..90}; do if sql "$role" 'SELECT 1' >/dev/null 2>&1; then break; fi; sleep 2; done
  sql "$role" 'SELECT 1'
done
scripts="$PWD/reliability/overlays/eks"
export ARCHIVE_DATE="$(date -u +%F)"
run_shell() {
  printf '%s\n' "$MYSQL_ROOT_PASSWORD" | docker run --rm -i --network "$id" -v "$id:/archive" \
    -v "$scripts:/scripts:ro" -e SCHEMA="govbiz_${2:-core}" -e ARCHIVE_DATE -e STOP_AFTER -e SELECTED_DELETION \
    --user 999:999 -e HOME=/tmp --entrypoint sh "$shell_image" -ec '
      if test -n "$SELECTED_DELETION"; then python3 /scripts/deletions.py; fi
      exec mysqlsh --mysql --ssl-mode=REQUIRED -uroot -h "$1" --passwords-from-stdin --py -f /scripts/mysql.py
    ' sh "$id-$1"
}
scan() {
  docker run --rm --network none -v "$id:/archive:ro" -v "$scripts:/scripts:ro" \
    -e SCHEMA="govbiz_$1" -e ARCHIVE_DATE -e STOP_AFTER -e SELECTED_DELETION \
    --user 999:999 --entrypoint python3 "$shell_image" /scripts/deletions.py
}
unset STOP_AFTER LIST_AFTER_ID SELECTED_DELETION
export MYSQL_PASSWORD="$(openssl rand -hex 24)"
for service in core catalog; do
  schema="govbiz_$service"
  migrations="../../backend/$service-service/src/main/resources/db/migration"
  # Use the real Flyway schemas, in version order, on the disposable server.
  ddl=$(python3 - "$migrations" <<'PY'
from pathlib import Path
import sys
for path in sorted(Path(sys.argv[1]).glob("V*__*.sql"), key=lambda p: int(p.name[1:].split("__")[0])):
    print(path.read_text(encoding="utf-8"))
PY
  )
  sql source "CREATE DATABASE $schema; USE $schema;
    CREATE USER '$schema'@'%' IDENTIFIED BY '$MYSQL_PASSWORD';
    GRANT ALL ON $schema.* TO '$schema'@'%';
    $ddl
    INSERT INTO support_program
      (id,source_code,source_program_id,title,organization,summary,categories,regions,
       target_description,application_period_raw,source_url,first_seen_at,last_seen_at,application_end_date)
    SELECT n, IF(n=6,'MSIT','BIZINFO'), IF(n=6,'P-1',CONCAT('P-',n)), CONCAT('공고 ',n),
           '기관','한글 ''인용'' 🎯',JSON_ARRAY('교육'),JSON_ARRAY('서울'),'기업','기간',
           'https://example.org','2025-12-31','2026-01-01 12:34:56.123456',NULL
      FROM (SELECT 1 n UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4
            UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7) ids;
    UPDATE support_program SET is_source_present=0 WHERE id=7;"
done
# A deletion larger than one page must remain discoverable without knowing the IDs.
sql source "USE govbiz_core;
  INSERT INTO support_program (id,source_code,source_program_id,title,organization,summary,categories,
    regions,target_description,application_period_raw,source_url)
    WITH RECURSIVE ids(n) AS (SELECT 101 UNION ALL SELECT n+1 FROM ids WHERE n<200)
    SELECT n,'MSIT',CONCAT('PAGE-',n),'추가 공고','기관','요약','[]','[]','기업','기간','url' FROM ids;"
# One Catalog transaction will remove 150 rows across multiple DELETE statements.
sql source "USE govbiz_catalog;
  INSERT INTO support_program (id,source_code,source_program_id,title,organization,summary,categories,
    regions,target_description,application_period_raw,source_url)
    WITH RECURSIVE ids(n) AS (SELECT 101 UNION ALL SELECT n+1 FROM ids WHERE n<248)
    SELECT n,'MSIT',IF(n=101,'P-2',CONCAT('BATCH-',n)),'일괄 복구','기관','요약','[]','[]','기업','기간','url' FROM ids;"
sql source 'CREATE TABLE govbiz_core.items(id INT PRIMARY KEY); INSERT INTO govbiz_core.items VALUES(1)'
sql source "INSERT INTO govbiz_core.support_program (id,source_code,source_program_id,title,organization,summary,categories,
  regions,target_description,application_period_raw,source_url) VALUES(8,'MSIT','FIRST','첫 삭제','기관','요약','[]','[]','기업','기간','url')"
run_shell source
sql source 'DELETE FROM govbiz_core.support_program WHERE id=8; FLUSH BINARY LOGS'
sql source 'CREATE TABLE govbiz_core.audit_marker(id INT PRIMARY KEY)'
sql source 'INSERT INTO govbiz_core.items VALUES(2)'
run_shell source
sql source "START TRANSACTION;
  UPDATE govbiz_core.items SET id=3 WHERE id=2;
  UPDATE govbiz_core.support_program SET title='삭제 직전' WHERE id=1;
  COMMIT;"
sql source 'START TRANSACTION;
  DELETE FROM govbiz_core.items;
  DELETE FROM govbiz_core.support_program WHERE id IN (1,2,3,4,5,7);
  DELETE FROM govbiz_core.support_program WHERE id BETWEEN 101 AND 200;
  DELETE FROM govbiz_catalog.support_program WHERE id IN (1,2);
  DELETE FROM govbiz_catalog.support_program WHERE id BETWEEN 101 AND 248;
  COMMIT;'
sql source "UPDATE govbiz_core.support_program SET title='삭제 이후' WHERE id=6"
sql source "DELETE FROM govbiz_catalog.support_program WHERE id=3"
run_shell source
run_shell source # idle interval must not invalidate the archive
core_events=$(scan core)
catalog_events=$(scan catalog)
python3 - "$core_events" "$catalog_events" <<'PY'
import json
import sys
def records(lines):
    return [json.loads(line[9:]) for line in lines.splitlines() if line.startswith("DELETION ")]
core, catalog = map(records, sys.argv[1:])
assert [item["rows"] for item in core] == [1, 106] and [item["rows"] for item in catalog] == [150, 1]
assert core[1]["gtid"] == catalog[0]["gtid"] and core[1]["committed_us"] > 0
assert all(len(row["keys_sha256"]) == 64 for row in core + catalog), (core, catalog)
assert "BATCH-" not in sys.argv[2] and "P-2" not in sys.argv[2]
assert "삭제 직전" not in sys.argv[1] and "P-1" not in sys.argv[1]
PY
select_event() {
  SELECTED_DELETION=$(sed -n 's/^DELETION //p' <<< "$core_events" | sed -n "${1}p")
  STOP_AFTER=$(python3 -c 'import sys,json;print(json.load(sys.stdin)["previous"])' <<< "$SELECTED_DELETION")
  export STOP_AFTER SELECTED_DELETION
}
select_event 1
first_event="$SELECTED_DELETION"
first_stop="$STOP_AFTER"
run_shell first
test "$(sql first 'SELECT COUNT(*) FROM govbiz_core.support_program WHERE id=8')" = 1
test "$(sql first 'SELECT COUNT(*) FROM govbiz_core.items')" = 1
select_event 2
stale=$(python3 -c 'import sys,json; print(json.dumps(dict(json.load(sys.stdin), rows=105)))' <<< "$SELECTED_DELETION")
if refusal=$(SELECTED_DELETION="$stale" scan core 2>&1) || ! grep -Fq 'Deletion changed after selection' <<< "$refusal"; then
  echo "Expected stale selection refusal, got: $refusal" >&2
  exit 1
fi
batch_event=$(sed -n 's/^DELETION //p' <<< "$catalog_events" | sed -n '1p')
SELECTED_DELETION="$batch_event" run_shell target catalog
unset SELECTED_DELETION
run_shell manual
test "$(sql manual "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name='govbiz_recovery'")" = 0
test "$(sql target 'SELECT COUNT(*) FROM govbiz_recovery.deleted_programs')" = 150
test "$(sql target 'SELECT COUNT(*) FROM govbiz_recovery.deleted_programs WHERE id=3')" = 0
test "$(sql manual 'SELECT * FROM govbiz_core.support_program ORDER BY id')" = "$(sql target 'SELECT * FROM govbiz_core.support_program ORDER BY id')"
test "$(sql target 'SELECT GROUP_CONCAT(id ORDER BY id) FROM govbiz_core.items')" = 1,3
test "$(sql target 'SELECT title FROM govbiz_core.support_program WHERE id=6')" = '공고 6'
test "$(sql source 'SELECT title FROM govbiz_core.support_program WHERE id=6')" = '삭제 이후'

# "target" is the isolated PITR copy. Only "source" receives selected rows.
recover() {
  printf '%s\n' "$MYSQL_ROOT_PASSWORD" | docker run --rm -i --network "$id" \
    -v "$worker:/scripts/selective_restore.py:ro" -e STOP_AFTER -e SCHEMA="govbiz_$1" \
    -e TARGET_HOST="$id-source" -e MYSQL_PASSWORD -e LIST_AFTER_ID -e SELECTED_DELETION -e PROGRAM_KEYS="$2" -e APPLY_PLAN="${3:-}" \
    --user 999:999 -e HOME=/tmp --entrypoint mysqlsh "$shell_image" --mysql --ssl-mode=REQUIRED \
    -uroot -h "$id-${copy_role:-target}" --passwords-from-stdin --py -f /scripts/selective_restore.py
}
preview() {
  recover "$@" | tee /dev/stderr | sed -nE 's/^PLAN ([a-f0-9]{64})$/\1/p' | grep -E '^[a-f0-9]{64}$'
}
rejected() {
  local output
  if output=$(recover "${@:2}" 2>&1) || ! grep -Fq "$1" <<< "$output"; then
    printf '%s\n' "Expected recovery refusal: $1" "$output" >&2
    exit 1
  fi
}
one='["BIZINFO:P-1"]'
pair='["BIZINFO:P-1","BIZINFO:P-2"]'
LIST_AFTER_ID=0 rejected 'Cannot combine' core "$one" "$(printf '%064d' 1)"
catalog_candidates=$(LIST_AFTER_ID=0 recover catalog null)
grep -Fxq 'CANDIDATES 100 govbiz_catalog' <<< "$catalog_candidates"
grep -Fq 'BIZINFO:P-3' <<< "$catalog_candidates"
test "$(sql source 'SELECT COUNT(*) FROM govbiz_catalog.support_program WHERE id<=2')" = 0
plan=$(preview core "$one")
pair_plan=$(preview core "$pair")
test "$(sql source 'SELECT COUNT(*) FROM govbiz_core.support_program')" = 1
sql source "USE govbiz_core;
  UPDATE support_program SET title='더 최근에 수정' WHERE id=6;
  INSERT INTO support_program (id,source_code,source_program_id,title,organization,summary,categories,
    regions,target_description,application_period_raw,source_url)
    SELECT n,'BIZINFO',k,'신규 공고','기관','요약','[]','[]','기업','기간','url'
    FROM (SELECT 3 n,'NEW' k UNION ALL SELECT 9,'p-4' UNION ALL SELECT 10,'P-2') fresh;
  UPDATE support_program SET is_source_present=0 WHERE id=10;"
current=$(sql source 'SELECT * FROM govbiz_core.support_program ORDER BY id')
# Inactive, re-created, case-equivalent and reused IDs must not appear. A matching
# ID at another provider is independent. Listing must not generate an approval.
first=$(LIST_AFTER_ID=0 recover core null)
second=$(LIST_AFTER_ID=198 recover core null)
grep -Fxq 'CANDIDATES 100 govbiz_core' <<< "$first"
grep -Fq -- '--list-candidates 198' <<< "$first"
grep -Fxq 'CANDIDATES 2 govbiz_core' <<< "$second"
python3 - "$first" "$second" <<'PY'
import json
import sys
lines = (sys.argv[1] + "\n" + sys.argv[2]).splitlines()
assert not any(line.startswith(("PLAN ", "RESTORED ")) for line in lines)
rows = [json.loads(line.removeprefix("CANDIDATE ")) for line in lines if line.startswith("CANDIDATE ")]
assert [row["program"] for row in rows] == ["BIZINFO:P-1", "BIZINFO:P-5"] + [f"MSIT:PAGE-{n}" for n in range(101, 201)]
assert rows[0]["title"] == "삭제 직전" and rows[0]["last_seen_at"] == "2026-01-01 12:34:56.123456"
PY
test "$(sql source 'SELECT * FROM govbiz_core.support_program ORDER BY id')" = "$current"
rejected 'identity conflict' core "$pair" "$pair_plan"
rejected 'identity conflict' core '["BIZINFO:P-3"]'
rejected 'identity conflict' core '["BIZINFO:P-4"]'
rejected 'invalid recovery row' core '["BIZINFO:P-7"]'
rejected 'invalid recovery row' core '["BIZINFO:p-1"]'
rejected 'invalid recovery row' core '["BIZINFO:absent"]'
rejected 'plan changed' core '["BIZINFO:P-5"]' "$plan"
rejected 'plan changed' catalog "$one" "$plan"
test "$(sql source 'SELECT * FROM govbiz_core.support_program ORDER BY id')" = "$current"
recover core "$one" "$plan"
test "$(sql source 'SELECT * FROM govbiz_core.support_program WHERE id=1')" = "$(sql target 'SELECT * FROM govbiz_core.support_program WHERE id=1')"
test "$(sql source 'SELECT * FROM govbiz_core.support_program WHERE id<>1 ORDER BY id')" = "$current"
rejected 'identity conflict' core "$one" "$plan"
test "$(sql source 'SELECT COUNT(*) FROM govbiz_core.items')" = 0
test "$(sql source 'SELECT COUNT(*) FROM govbiz_catalog.support_program WHERE id<=2')" = 0
catalog_plan=$(preview catalog "$pair")
batch_preview=$(SELECTED_DELETION="$batch_event" recover catalog null)
grep -Fq 'total=150 missing=150 existing=0' <<< "$batch_preview"
test "$(grep -c '^Missing ' <<< "$batch_preview")" = 150
if grep -Fq 'BIZINFO:P-3 ' <<< "$batch_preview"; then exit 1; fi
stale_plan=$(sed -nE 's/^PLAN ([a-f0-9]{64})$/\1/p' <<< "$batch_preview")
test "$(sql source 'SELECT COUNT(*) FROM govbiz_catalog.support_program WHERE id>=101')" = 0
# Only the first INSERT is permitted. The second must fail inside the transaction.
sql source "ALTER USER 'govbiz_catalog'@'%' WITH MAX_UPDATES_PER_HOUR 1"
rejected '1226' catalog "$pair" "$catalog_plan"
test "$(sql source 'SELECT COUNT(*) FROM govbiz_catalog.support_program WHERE id<=2')" = 0
sql source "ALTER USER 'govbiz_catalog'@'%' WITH MAX_UPDATES_PER_HOUR 0"
recover catalog "$pair" "$catalog_plan"
test "$(sql source 'SELECT * FROM govbiz_catalog.support_program WHERE id<=2 ORDER BY id')" = "$(sql target 'SELECT * FROM govbiz_catalog.support_program WHERE id<=2 ORDER BY id')"
# An approval must be reviewed again after two notices are brought back separately.
export SELECTED_DELETION="$batch_event"
rejected 'plan changed' catalog null "$stale_plan"
sql source "UPDATE govbiz_catalog.support_program SET title='재등록 후 수정' WHERE id=2"
batch_preview=$(recover catalog null)
grep -Fq 'total=150 missing=148 existing=2' <<< "$batch_preview"
test "$(grep -c '^Missing ' <<< "$batch_preview")" = 148
test "$(grep -c '^Existing ' <<< "$batch_preview")" = 2
grep -Fq 'Missing MSIT:P-2 ' <<< "$batch_preview"
grep -Fq 'title="일괄 복구"' <<< "$batch_preview"
grep -Fq 'Existing BIZINFO:P-2 ' <<< "$batch_preview"
batch_plan=$(sed -nE 's/^PLAN ([a-f0-9]{64})$/\1/p' <<< "$batch_preview")
test "${#batch_plan}" = 64
sql source "ALTER USER 'govbiz_catalog'@'%' WITH MAX_UPDATES_PER_HOUR 10"
rejected '1226' catalog null "$batch_plan"
test "$(sql source 'SELECT COUNT(*) FROM govbiz_catalog.support_program WHERE id>=101')" = 0
sql source "ALTER USER 'govbiz_catalog'@'%' WITH MAX_UPDATES_PER_HOUR 0"
before=$(sql source 'SELECT @@GLOBAL.gtid_executed')
grep -Fxq "RESTORED 148 govbiz_catalog $batch_plan" <<< "$(recover catalog null "$batch_plan")"
# All 148 successful inserts must generate exactly one committed transaction.
grep -Eq '^[0-9a-f-]+:[0-9]+$' <<< "$(sql source "SELECT GTID_SUBTRACT(@@GLOBAL.gtid_executed,'$before')")"
test "$(sql source 'SELECT * FROM govbiz_catalog.support_program WHERE id>=101 ORDER BY id')" = "$(sql target 'SELECT * FROM govbiz_catalog.support_program WHERE id>=101 ORDER BY id')"
test "$(sql source 'SELECT title FROM govbiz_catalog.support_program WHERE id=2')" = '재등록 후 수정'
test "$(sql source 'SELECT COUNT(*) FROM govbiz_catalog.support_program WHERE id=3')" = 0
no_changes=$(recover catalog null)
grep -Fxq 'NO_CHANGES govbiz_catalog' <<< "$no_changes"
if grep -q '^PLAN ' <<< "$no_changes"; then exit 1; fi
rejected 'plan changed' catalog null "$batch_plan"
unset SELECTED_DELETION
grep -Fxq 'CANDIDATES 1 govbiz_catalog' <<< "$(LIST_AFTER_ID=0 recover catalog null)"
# The separately deleted row is still individually recoverable.
separate='["BIZINFO:P-3"]'
recover catalog "$separate" "$(preview catalog "$separate")"
test "$(sql source 'SELECT * FROM govbiz_catalog.support_program WHERE id<>2 ORDER BY id')" = "$(sql target 'SELECT * FROM govbiz_catalog.support_program WHERE id<>2 ORDER BY id')"
grep -Fxq 'CANDIDATES 0 govbiz_catalog' <<< "$(LIST_AFTER_ID=0 recover catalog null)"
# The first deletion after a full backup can be recovered independently on Core.
(
  export SELECTED_DELETION="$first_event" STOP_AFTER="$first_stop" copy_role=first
  first_plan=$(preview core null)
  grep -Fxq "RESTORED 1 govbiz_core $first_plan" <<< "$(recover core null "$first_plan")"
  test "$(sql source 'SELECT * FROM govbiz_core.support_program WHERE id=8')" = "$(sql first 'SELECT * FROM govbiz_core.support_program WHERE id=8')"
)
remaining='["BIZINFO:P-5"]'
last_plan=$(preview core "$remaining")
sql source "INSERT INTO govbiz_core.support_program_sync_status (source_code,published_generation) VALUES ('BIZINFO',12)"
rejected 'Publication changed' core "$remaining" "$last_plan"
changed=$(LIST_AFTER_ID=0 recover core null)
grep -Fq 'SKIPPED BIZINFO' <<< "$changed"
grep -Fxq 'CANDIDATES 100 govbiz_core' <<< "$changed"
if grep -Fq 'BIZINFO:P-5' <<< "$changed"; then exit 1; fi
sql source 'ALTER TABLE govbiz_core.support_program MODIFY title VARCHAR(501) NOT NULL'
rejected 'Schema mismatch' core "$remaining" "$last_plan"
LIST_AFTER_ID=0 rejected 'Schema mismatch' core null
test "$(sql source 'SELECT COUNT(*) FROM govbiz_core.support_program WHERE id=5')" = 0
printf '%s\n' 'Verified manual and automatic PITR, selective recovery, 150 transaction IDs, 148 atomic inserts, two existing notices and unrelated later writes.'
