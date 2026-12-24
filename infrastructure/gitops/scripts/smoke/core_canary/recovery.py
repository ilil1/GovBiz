"""Disposable Core database recovery and Pod replacement drills."""
import json
import re
import secrets
import time

import yaml

if __package__:
    from . import lab
else:
    import lab

SOURCE = "core-mysql"
TARGET = "restored-mysql"
BASE = lab.ROOT / "infrastructure/gitops/applications/base/core-service"
DB = "govbiz_core"
ROWS = "SELECT * FROM support_program ORDER BY id"
PROBE = """
import json, urllib.request, urllib.error
url = "http://core-service:8080/api/v1/support-programs/detail?sourceCode=BIZINFO&sourceProgramId=lab-2"
try:
    with urllib.request.urlopen(url, timeout=2) as response:
        print(json.load(response)["title"])
except urllib.error.HTTPError as exc:
    print("http", exc.code)
except (OSError, TimeoutError):
    print("unavailable")
"""


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def elapsed(start):
    return round(time.monotonic() - start, 2)


def sql(pod, statement):
    require(pod in (SOURCE, TARGET), "Invalid lab database")
    return lab.kube("exec", "-i", pod, "--", "sh", "-ec",
                    'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=TCP -h127.0.0.1 -uroot --default-character-set=utf8mb4 -BN govbiz_core',
                    data=statement.encode())


def setup():
    lab.runtime_secret()
    lab.kube("create", "-f", "-", data=json.dumps({
        "apiVersion": "v1", "kind": "Secret", "metadata": {"name": "drill-admin"},
        "stringData": {"root": secrets.token_hex(24)}}).encode())
    for index, name in enumerate((SOURCE, TARGET), 1):
        lab.pod(name, "mysql:8.4", 3306, args=[f"--server-id={index}", "--log-bin=binlog",
                "--relay-log=relay", "--replica-parallel-workers=0", "--skip-replica-start"],
                env=[{"name": "MYSQL_DATABASE", "value": DB}, {"name": "MYSQL_USER", "value": DB},
                     {"name": "MYSQL_ROOT_PASSWORD", "valueFrom": {"secretKeyRef": {
                         "name": "drill-admin", "key": "root"}}},
                     {"name": "MYSQL_PASSWORD", "valueFrom": {"secretKeyRef": {
                         "name": "core-runtime", "key": "SPRING_DATASOURCE_PASSWORD"}}}],
                readinessProbe={
                    "exec": {"command": ["sh", "-ec", 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" '
                                         'mysql --protocol=TCP -h127.0.0.1 -uroot -BN govbiz_core -e "SELECT 1"']},
                    "periodSeconds": 5, "timeoutSeconds": 4,
                })
    lab.pod("observer", "python:3.12-alpine", 9091, command=["sleep", "3600"])
    lab.pod("redis", "redis:7.4", 6379)
    lab.kube("wait", "--for=condition=Ready", "pod/observer", "pod/redis", "pod/" + SOURCE,
             "pod/" + TARGET, "--timeout=300s")
    deployment = yaml.safe_load((BASE / "deployment.yaml").read_text())
    lab.configure_core(deployment, lab.IMAGE)
    deployment["spec"]["replicas"] = 1
    lab.apply(yaml.safe_load((BASE / "service.yaml").read_text()))
    lab.apply(deployment)
    ready()
    print("Core with isolated MySQL and Redis ready")


def ready():
    lab.kube("rollout", "status", "deployment/core-service", "--timeout=300s")


def probe():
    return lab.kube("exec", "observer", "--", "python", "-c", PROBE)


def checkpoint():
    file, pos, *_ = sql(SOURCE, "SHOW BINARY LOG STATUS").split()
    require(re.fullmatch(r"binlog\.\d+", file) and int(pos) > 0, "Unexpected binary log")
    return file, int(pos)


def coordinates(dump):
    match = re.search(r"^-- CHANGE REPLICATION SOURCE TO SOURCE_LOG_FILE='(binlog\.\d+)', SOURCE_LOG_POS=(\d+);",
                      dump, re.MULTILINE)
    require(match and int(match[2]) > 0, "Missing backup coordinates")
    return match[1], int(match[2])


def replica():
    lines = lab.kube("exec", TARGET, "--", "sh", "-ec",
                     'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=TCP -h127.0.0.1 -uroot -E -e "SHOW REPLICA STATUS"').splitlines()
    return dict(line.strip().split(": ", 1) for line in lines if ": " in line.strip())


def reached(file, pos, *, replay):
    status = replica()
    require(status.get("Last_IO_Errno") == status.get("Last_SQL_Errno") == "0",
            "MySQL replication failed")
    if replay:
        return (status.get("Replica_SQL_Running") == "No" and status.get("Relay_Source_Log_File") == file
                and int(status["Exec_Source_Log_Pos"]) == pos)
    return status.get("Source_Log_File") == file and int(status["Read_Source_Log_Pos"]) >= pos


def insert(number):
    sql(SOURCE, f"""INSERT INTO support_program
        (source_code, source_program_id, title, organization, summary, categories, regions,
         target_description, application_period_raw, source_url)
        VALUES ('BIZINFO','lab-{number}','복구공고{number}','기관','요약','["교육"]','["서울"]',
                '기업','상시','https://example.org/{number}')""")


def restore():
    password = secrets.token_hex(16)  # MySQL replication accepts at most 32 characters.
    sql(SOURCE, f"CREATE USER 'drill'@'%' IDENTIFIED BY '{password}'; GRANT REPLICATION SLAVE ON *.* TO 'drill'@'%';")
    insert(1)
    dump = lab.kube("exec", SOURCE, "--", "sh", "-ec",
                    'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump --protocol=TCP -h127.0.0.1 -uroot --single-transaction --source-data=2 '
                    '--set-gtid-purged=OFF --hex-blob --default-character-set=utf8mb4 govbiz_core')
    file, start = coordinates(dump)
    sql(TARGET, f"""CHANGE REPLICATION SOURCE TO SOURCE_HOST='{SOURCE}', SOURCE_USER='drill',
        SOURCE_PASSWORD='{password}', GET_SOURCE_PUBLIC_KEY=1, SOURCE_LOG_FILE='{file}', SOURCE_LOG_POS={start};
        START REPLICA IO_THREAD;""")
    insert(2)
    sql(SOURCE, "UPDATE support_program SET title='수정된 공고' WHERE source_program_id='lab-1'")
    expected = sql(SOURCE, ROWS)
    require(probe() == "복구공고2", "Baseline detail API mismatch")
    before = checkpoint()
    print("Snapshot and recovery boundary", (file, start), before)
    started = time.monotonic()
    sql(SOURCE, "DELETE FROM support_program WHERE source_code='BIZINFO' AND source_program_id IN ('lab-1','lab-2')")
    after = checkpoint()
    require(file == before[0] == after[0] and start < before[1] < after[1], "Invalid recovery window")
    require(not sql(SOURCE, ROWS), "Data loss did not occur")
    missing = probe()
    print("After deletion", missing)
    require(missing == "http 404", "Expected missing program")
    lab.wait(lambda: reached(*after, replay=False), 60)
    sql(TARGET, "STOP REPLICA IO_THREAD")
    sql(SOURCE, "SET GLOBAL super_read_only=ON")
    sql(TARGET, dump)
    require(sql(TARGET, "SELECT title FROM support_program") == "복구공고1", "Snapshot mismatch")
    sql(TARGET, f"START REPLICA SQL_THREAD UNTIL SOURCE_LOG_FILE='{file}', SOURCE_LOG_POS={before[1]}")
    lab.wait(lambda: reached(*before, replay=True), 60)
    require(sql(TARGET, ROWS) == expected, "Recovered data differs")
    sql(TARGET, "RESET REPLICA ALL")
    restored = elapsed(started)
    print("Recovered both records", restored)
    lab.kube("patch", "service", SOURCE, "--type=merge", "-p", json.dumps({"spec": {"selector": {"lab": TARGET}}}))
    lab.kube("rollout", "restart", "deployment/core-service")
    ready()
    lab.wait(lambda: probe() == "복구공고2", 90)
    require(not sql(SOURCE, ROWS) and sql(TARGET, ROWS) == expected, "Cutover mismatch")
    return {"file": file, "backupPosition": start, "restorePosition": before[1], "receivedPosition": after[1],
            "matchedRows": 2, "databaseSeconds": restored, "apiSeconds": elapsed(started)}


def route_recovery():
    require(probe() == "복구공고2", "Detail API unavailable before routing drill")
    started = time.monotonic()
    try:
        lab.kube("patch", "service", lab.CORE, "--type=merge", "-p",
                 '{"spec":{"selector":{"drill-unreachable":"true"}}}')
        lab.wait(lambda: probe() == "unavailable", 30)
        detected = elapsed(started)
    finally:
        lab.kube("patch", "service", lab.CORE, "--type=merge", "-p",
                 '{"spec":{"selector":{"drill-unreachable":null}}}')
    lab.wait(lambda: probe() == "복구공고2", 60)
    recovered = elapsed(started)
    require(all(probe() == "복구공고2" for _ in range(5)), "Unstable route")
    return {"detectedSeconds": detected, "apiSeconds": recovered, "postChecks": 5}


def pod_recovery():
    pods = json.loads(lab.kube("get", "pods", "-l", "app.kubernetes.io/name=core-service", "-ojson"))["items"]
    old, = [p["metadata"] for p in pods if not p["metadata"].get("deletionTimestamp")]
    require(probe() == "복구공고2", "API unavailable before Pod deletion")
    started = time.monotonic()
    lab.kube("delete", "pod", old["name"], "--wait=false")
    failures = 0
    first_failure = None
    while elapsed(started) < 300:
        response = probe()
        if response in ("unavailable", "http 503"):
            failures += 1
            if first_failure is None:
                first_failure = elapsed(started)
        elif first_failure is not None and response == "복구공고2":
            break
        time.sleep(1)
    else:
        raise RuntimeError("Expected observed API outage followed by recovery")
    recovered = elapsed(started)
    ready()
    pods = json.loads(lab.kube("get", "pods", "-l", "app.kubernetes.io/name=core-service", "-ojson"))["items"]
    new, = [p["metadata"] for p in pods if not p["metadata"].get("deletionTimestamp")]
    require(new["uid"] != old["uid"] and all(probe() == "복구공고2" for _ in range(5)), "Unstable replacement")
    return {"previousPod": old["name"], "replacementPod": new["name"], "failedSamples": failures,
            "firstFailureSeconds": first_failure, "apiSeconds": recovered, "postChecks": 5}


if __name__ == "__main__":
    lab.isolated()
    setup()
    for name, drill in (("pitr", restore), ("pod-recovery", pod_recovery), ("route-recovery", route_recovery)):
        result = drill()
        print(name, result)
        (lab.WORK / f"{name}.json").write_text(json.dumps(result, indent=2))
