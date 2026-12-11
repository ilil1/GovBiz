"""Synthetic Compose backup apply with a real Django admission gate.

The test uses a private network and tmpfs volumes. Only the tmpfs volume
options and the disabled production safety flag are substituted.
"""

import io
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import ops_compose_maintenance_operation as operation
import ops_compose_maintenance_quiesce as quiet
import ops_compose_maintenance_volume as volume
import ops_compose_maintenance_api_last as api_last
import ops_compose_maintenance_recovery as recovery
import test_ops_compose_maintenance_capture_integration as fixture
import test_ops_compose_maintenance_integration as integration


class BackupApplyIntegrationTests(fixture.MaintenanceComposeCaptureTests):
    # Run only the new path, not the inherited component tests.
    test_tmpfs_with_volume_options_and_global_writer_guards_substituted = None
    test_real_mysql_shared_seed_database_copy_requires_all_evidence = None

    def setUp(self):
        self.ops_image = os.environ.get("OPS_COMPOSE_MAINTENANCE_OPS_IMAGE")
        if not self.ops_image:
            self.skipTest("Explicit isolated Ops image is required")
        original = fixture.run
        self.network = "govbizsynthetic" + uuid4().hex[:14]
        original(["docker", "network", "create", self.network])
        self.addCleanup(lambda: original(["docker", "network", "rm", self.network]))

        def on_network(args, **kwargs):
            args = list(args)
            service = None
            if args[:2] == ["docker", "create"] and "--network=none" in args:
                args[args.index("--network=none")] = "--network=" + self.network
                service = next(
                    (value.split("=", 1)[1] for value in args if value.startswith("com.docker.compose.service=")),
                    None,
                )
                if any(value == "com.docker.compose.service=ops-mysql" for value in args):
                    args[2:2] = ["--network-alias=ops-mysql"]
            try:
                return original(args, **kwargs)
            except RuntimeError as error:
                if service:
                    raise RuntimeError(f"Synthetic {service} creation failed: {error}") from None
                raise

        self.enterContext(patch.object(fixture, "run", side_effect=on_network))
        self.enterContext(patch.object(integration, "run", side_effect=on_network))
        super().setUp()

    def create_container(self, service, image, options, command, *, start=True):
        options = list(options)
        if service in {"ops-service", "ops-sync", "evaluation-runner", "prefect"}:
            options += ["--init"]
        if service in {"ops-service", "ops-sync"}:
            image = self.ops_image
            options += [
                "--env", "DB_HOST=ops-mysql",
                "--env", "DB_NAME=govbiz_ops_llmops",
                "--env", "DB_PORT=3306",
                "--env", "DB_USER=root",
                "--env", "DB_PASSWORD=" + self.password,
                "--env", "DJANGO_SECRET_KEY=synthetic-only-secret",
                "--env", "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1",
                "--env", "DJANGO_DEBUG=false",
            ]
            if service == "ops-service":
                command = ["manage.py", "runserver", "0.0.0.0:8000", "--noreload"]
            else:
                start = True
        if service == "prefect":
            options += [
                "--health-cmd", "python -c 'import sys;sys.exit(0)'",
                "--health-interval", "1s",
                "--health-timeout", "2s",
                "--health-retries", "10",
            ]
        return super().create_container(service, image, options, command, start=start)

    def test_restarted_api_readiness_without_backup(self):
        api_id = self.identities["ops-service"]
        fixture.run(
            ["docker", "exec", api_id, "python", "manage.py", "migrate", "--noinput"],
            timeout=180,
        )
        api_last._api_ready(api_id)
        fixture.run(["docker", "stop", "--time", "30", api_id], timeout=45)
        api_last._start(api_id)
        try:
            api_last._api_ready(api_id)
        except ValueError:
            code = (
                "import urllib.request,urllib.error\n"
                "try:\n"
                " r=urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready',timeout=4)\n"
                " print('diagnostic http',r.status)\n"
                "except urllib.error.HTTPError as e: print('diagnostic http',e.code)\n"
                "except urllib.error.URLError as e: print('diagnostic reason',type(e.reason).__name__,getattr(e.reason,'errno',None))\n"
            )
            print(fixture.run(["docker", "exec", api_id, "python", "-c", code]).decode().strip(), flush=True)
            for attempt in range(20):
                try:
                    time.sleep(1)
                    api_last._api_ready(api_id)
                    print("diagnostic ready after seconds", attempt + 1, flush=True)
                    break
                except ValueError:
                    continue
            self.fail("API readiness failed immediately after restart")

    def test_real_backup_apply_resumes_original_gate_and_writers(self):
        real_read_json = quiet.database.read_json

        if not Path("/mnt/c").exists():
            def local_host_free():
                disk = os.statvfs(Path.home())
                return disk.f_bavail * disk.f_frsize

            self.enterContext(
                patch.object(fixture.capture, "host_c_free_bytes", side_effect=local_host_free)
            )

        def inspect_tmpfs(args):
            details = real_read_json(args)
            if args[:3] == ["docker", "volume", "inspect"] and args[3] in self.volumes:
                if len(details) != 1 or details[0].get("Labels", {}).get("ai.govbiz.synthetic") != self.project:
                    raise AssertionError("Synthetic volume identity differs")
                details[0]["Options"] = None
            return details

        self.enterContext(patch.object(operation, "SYNC_RECOVERY_VERIFIED", True))
        self.enterContext(patch.object(quiet.database, "read_json", side_effect=inspect_tmpfs))
        fixture.run(
            ["docker", "exec", self.identities["ops-service"], "python", "manage.py", "migrate", "--noinput"],
            timeout=180,
        )
        api_id = self.identities["ops-service"]
        api_last._api_ready(api_id)
        real_ready = api_last._api_ready

        def ready_with_diagnostic(identity):
            try:
                return real_ready(identity)
            except ValueError:
                code = (
                    "import urllib.request,urllib.error\n"
                    "try:\n"
                    " r=urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready',timeout=4)\n"
                    " print('diagnostic http',r.status)\n"
                    "except urllib.error.HTTPError as e: print('diagnostic http',e.code)\n"
                    "except urllib.error.URLError as e: print('diagnostic reason',type(e.reason).__name__,getattr(e.reason,'errno',None))\n"
                    "except Exception as e: print('diagnostic transport',type(e).__name__)\n"
                )
                result = fixture.run(["docker", "exec", identity, "python", "-c", code])
                print(result.decode("utf-8").strip(), flush=True)
                state = json.loads(fixture.run(["docker", "inspect", identity]))[0]["State"]
                print("diagnostic state", state["Status"], state["ExitCode"], state["OOMKilled"], flush=True)
                raise

        self.enterContext(patch.object(api_last, "_api_ready", side_effect=ready_with_diagnostic))
        original, _ = self.prefect_copies()
        with sqlite3.connect(original / "prefect.db") as db:
            db.execute("UPDATE deployment_schedule SET active=0")
        buffer = io.BytesIO()
        volume.capture(original, buffer)
        helper = Path(volume.__file__).read_text(encoding="utf-8")
        code = (
            "import sys,pathlib; env={'__name__':'synthetic'}; exec(" + repr(helper) + ",env); "
            "env['restore'](pathlib.Path('/var/lib/prefect'),sys.stdin.buffer)"
        )
        fixture.run(
            ["docker", "exec", "-i", self.identities["prefect"], "python", "-c", code],
            data=buffer.getvalue(),
        )
        with tempfile.TemporaryDirectory(
            prefix="govbiz-apply-synthetic-",
            dir=os.environ.get("GOVBIZ_SYNTHETIC_PRIVATE_DIR", Path.home()),
        ) as private:
            directory = Path(private)
            key = directory / "key"
            key.write_bytes(secrets.token_hex(32).encode())
            key.chmod(0o600)
            output = directory / "snapshot.enc"
            before = operation.admission_status(self.identities["ops-service"])
            self.assertTrue(before["accepting"])
            report = operation.apply(
                project=self.project,
                identities=self.identities,
                results_volume=self.project + "_ops-results",
                prefect_volume=self.project + "_prefect-data",
                output=output,
                key_file=key,
                host_free_bytes=operation.host_free_bytes(),
                stop_and_pause=True,
            )
            self.assertEqual(report["status"], "VERIFIED")
            self.assertTrue(output.is_file())
            self.assertFalse(Path(str(output) + ".recovery").exists())
            after = operation.admission_status(self.identities["ops-service"])
            self.assertTrue(after["accepting"])
            self.assertEqual(after["version"], before["version"] + 2)
            for service in ("ops-service", "ops-sync", "evaluation-runner", "prefect"):
                state = json.loads(fixture.run(["docker", "inspect", self.identities[service]]))[0]["State"]
                self.assertTrue(state["Running"], service)

    def test_killed_before_database_capture_recovers_original_gate_and_writers(self):
        real_read_json = quiet.database.read_json

        if not Path("/mnt/c").exists():
            def local_host_free():
                disk = os.statvfs(Path.home())
                return disk.f_bavail * disk.f_frsize

            self.enterContext(
                patch.object(fixture.capture, "host_c_free_bytes", side_effect=local_host_free)
            )

        def inspect_tmpfs(args):
            details = real_read_json(args)
            if args[:3] == ["docker", "volume", "inspect"] and args[3] in self.volumes:
                if len(details) != 1 or details[0].get("Labels", {}).get("ai.govbiz.synthetic") != self.project:
                    raise AssertionError("Synthetic volume identity differs")
                details[0]["Options"] = None
            return details

        # Restrict this failure fixture to its own labelled Docker resources.
        # The global evidence-writer boundary is verified separately.
        def scoped_evidence_writers(source):
            ids = fixture.run([
                "docker", "ps", "-aq", "--no-trunc", "--filter",
                "label=ai.govbiz.synthetic=" + self.project,
            ]).decode().split()
            for identity in ids:
                item = quiet.storage.inspect(identity)
                if not item["State"]["Running"]:
                    continue
                for mount in item["Mounts"]:
                    if mount.get("Type") != "bind" or not mount.get("RW"):
                        continue
                    other = quiet._host_path(mount.get("Source"))
                    if other == source or other.startswith(source + "/") or source.startswith(other + "/"):
                        raise ValueError("Synthetic evidence source has a writer")

        self.enterContext(patch.object(operation, "SYNC_RECOVERY_VERIFIED", True))
        self.enterContext(patch.object(quiet.database, "read_json", side_effect=inspect_tmpfs))
        self.enterContext(patch.object(quiet, "_check_evidence_writers", side_effect=scoped_evidence_writers))
        api_id = self.identities["ops-service"]
        fixture.run(["docker", "exec", api_id, "python", "manage.py", "migrate", "--noinput"], timeout=180)
        api_last._api_ready(api_id)
        original, _ = self.prefect_copies()
        with sqlite3.connect(original / "prefect.db") as db:
            db.execute("UPDATE deployment_schedule SET active=0")
        buffer = io.BytesIO()
        volume.capture(original, buffer)
        helper = Path(volume.__file__).read_text(encoding="utf-8")
        code = (
            "import sys,pathlib; env={'__name__':'synthetic'}; exec(" + repr(helper) + ",env); "
            "env['restore'](pathlib.Path('/var/lib/prefect'),sys.stdin.buffer)"
        )
        fixture.run(["docker", "exec", "-i", self.identities["prefect"], "python", "-c", code], data=buffer.getvalue())
        with tempfile.TemporaryDirectory(
            prefix="govbiz-kill-synthetic-",
            dir=os.environ.get("GOVBIZ_SYNTHETIC_PRIVATE_DIR", Path.home()),
        ) as private:
            directory = Path(private)
            key = directory / "key"
            key.write_bytes(secrets.token_hex(32).encode())
            key.chmod(0o600)
            output, marker = directory / "snapshot.enc", directory / "at-dump"
            before = operation.admission_status(api_id)
            payload = {
                "project": self.project,
                "identities": self.identities,
                "results_volume": self.project + "_ops-results",
                "prefect_volume": self.project + "_prefect-data",
                "output": str(output),
                "key_file": str(key),
                "host_free_bytes": operation.host_free_bytes(),
                "stop_and_pause": True,
                "marker": str(marker),
                "volumes": self.volumes,
            }
            child_code = r'''import json,sys,time,types
from pathlib import Path
try: import yaml
except ModuleNotFoundError:
    y=types.ModuleType('yaml')
    y.SafeLoader=type('Loader',(),{'add_constructor':classmethod(lambda *a:None)})
    y.resolver=types.SimpleNamespace(BaseResolver=types.SimpleNamespace(DEFAULT_MAPPING_TAG='unused'))
    sys.modules['yaml']=y
import ops_compose_maintenance_capture as capture
import ops_compose_maintenance_operation as operation
import ops_compose_maintenance_quiesce as quiet
p=json.loads(sys.argv[1]); marker=p.pop('marker'); volumes=p.pop('volumes')
operation.SYNC_RECOVERY_VERIFIED=True
real=quiet.database.read_json
def read_json(args):
    details=real(args)
    if args[:3]==['docker','volume','inspect'] and args[3] in volumes:
        assert len(details)==1 and details[0].get('Labels',{}).get('ai.govbiz.synthetic')==p['project']
        details[0]['Options']=None
    return details
quiet.database.read_json=read_json
def evidence(source):
    ids=quiet.storage.run(['docker','ps','-aq','--no-trunc','--filter','label=ai.govbiz.synthetic='+p['project']]).decode().split()
    for identity in ids:
        item=quiet.storage.inspect(identity)
        if not item['State']['Running']: continue
        for mount in item['Mounts']:
            if mount.get('Type')!='bind' or not mount.get('RW'): continue
            other=quiet._host_path(mount.get('Source'))
            if other==source or other.startswith(source+'/') or source.startswith(other+'/'): raise ValueError('Synthetic evidence source has a writer')
quiet._check_evidence_writers=evidence
def before_dump(*args,**kwargs):
    Path(marker).write_text('ready',encoding='utf-8')
    while True: time.sleep(1)
capture.mysql_snapshot=before_dump
operation.apply(**p)
'''
            child_runner = (
                "import sys,traceback\n"
                "try:\n exec(" + repr(child_code) + ")\n"
                "except BaseException as e:\n"
                " t=traceback.extract_tb(e.__traceback__)\n"
                " print('diagnostic child',type(e).__name__,t[-1].name if t else 'unknown',file=sys.stderr,flush=True)\n"
                " sys.exit(1)\n"
            )
            child = subprocess.Popen(
                [sys.executable, "-B", "-c", child_runner, json.dumps(payload)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            try:
                deadline = time.monotonic() + 180
                while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.25)
                if not marker.exists() and child.poll() is not None:
                    error = child.communicate(timeout=5)[1].decode("utf-8", errors="replace")
                    for line in error.splitlines():
                        if line.startswith("diagnostic child "):
                            words = line.split()
                            if len(words) == 4 and all(word.replace("_", "").isalnum() for word in words[2:]):
                                print(line, flush=True)
                self.assertTrue(marker.exists(), "Synthetic child did not reach the dump boundary")
                self.assertTrue(Path(str(output) + ".recovery").is_file())
                query = fixture.capture.mysql_query(self.identities["ops-mysql"], "govbiz_ops_llmops")
                self.assertEqual(quiet.check_quiet(query), before["version"] + 1)
                for service in ("ops-service", "ops-sync", "evaluation-runner", "prefect"):
                    state = json.loads(fixture.run(["docker", "inspect", self.identities[service]]))[0]["State"]
                    self.assertFalse(state["Running"], service)
                child.kill()
                child.wait(timeout=10)
                self.assertNotEqual(child.returncode, 0)
                result = recovery.recover(Path(str(output) + ".recovery"), key)
                self.assertEqual(result["status"], "RESTORED")
                self.assertFalse(Path(str(output) + ".recovery").exists())
                after = operation.admission_status(api_id)
                self.assertTrue(after["accepting"])
                self.assertEqual(after["version"], before["version"] + 2)
                self.assertFalse(output.exists())
                for service in ("ops-service", "ops-sync", "evaluation-runner", "prefect"):
                    state = json.loads(fixture.run(["docker", "inspect", self.identities[service]]))[0]["State"]
                    self.assertTrue(state["Running"], service)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
                child.stderr.close()
