#!/usr/bin/env bash
# Real MySQL 8.4 source and empty restore target. No host ports or AWS credentials.
set -euo pipefail
cd "$(dirname "$0")/../reliability/eks"
id="govbiz-drill-$(openssl rand -hex 8)"
export MYSQL_ROOT_PASSWORD="$(openssl rand -hex 24)"
docker network create --internal "$id" >/dev/null
trap 'docker rm -f "$id-source" "$id-target" >/dev/null; docker volume rm "$id"; docker network rm "$id"' EXIT
docker volume create "$id" >/dev/null
shell_image=$(awk '/image: mysql:/{print $2}' backup.yaml)
server_image=mysql:8.4@$(awk '/digest:/{print $2}' ../../charts/govbiz-mysql/environments/eks/core-mysql/values.yaml)
docker run --rm --network none -v "$id:/archive" --entrypoint chown "$shell_image" 999:999 /archive
for role in source target; do
  docker run -d --name "$id-$role" --network "$id" -e MYSQL_ROOT_PASSWORD "$server_image" \
    --performance-schema=OFF --gtid-mode=ON --enforce-gtid-consistency=ON >/dev/null
done
sql() {
  docker exec "$id-$1" sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -h127.0.0.1 -BN -e "$1"' sh "$2"
}
for role in source target; do
  for i in {1..90}; do if sql "$role" 'SELECT 1' >/dev/null 2>&1; then break; fi; sleep 2; done
  sql "$role" 'SELECT 1'
done
run_shell() {
  printf '%s\n' "$MYSQL_ROOT_PASSWORD" | docker run --rm -i --network "$id" -v "$id:/archive" \
    -v "$PWD/mysql.py:/scripts/mysql.py:ro" -e SCHEMA=govbiz_core -e ARCHIVE_DATE="$(date -u +%F)" -e STOP_AFTER \
    --user 999:999 -e HOME=/tmp --entrypoint mysqlsh "$shell_image" --mysql --ssl-mode=REQUIRED -uroot -h "$id-$1" --passwords-from-stdin --py -f /scripts/mysql.py
}
unset STOP_AFTER
sql source 'CREATE DATABASE govbiz_core; CREATE TABLE govbiz_core.items(id INT PRIMARY KEY); INSERT INTO govbiz_core.items VALUES(1)'
run_shell source
sql source 'INSERT INTO govbiz_core.items VALUES(2)'
run_shell source
sql source 'UPDATE govbiz_core.items SET id=3 WHERE id=2'
point=$(sql source "SELECT CONCAT(@@server_uuid,':',SUBSTRING_INDEX(@@gtid_executed,'-',-1))")
sql source 'DELETE FROM govbiz_core.items'
run_shell source
run_shell source # idle interval must not invalidate the archive
export STOP_AFTER="$point"
run_shell target
test "$(sql target 'SELECT GROUP_CONCAT(id ORDER BY id) FROM govbiz_core.items')" = 1,3
