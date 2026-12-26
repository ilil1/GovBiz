"""Offline checks for the operator-only support program recovery path."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import recover_programs
import restore_mysql
import selective_restore as recovery
from infrastructure.gitops.scripts.release.app_manifests import build


NAME = "restore-abcdef000123"
STOP = "abababab-3333-4444-5555-aaaaaaaaaaaa:94"
KEYS = ["BIZINFO:P-1", "MSIT:P-1"]


class SelectiveRestore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archive = build(ROOT / "infrastructure/gitops/reliability/overlays/eks")
        cls.job = list(restore_mysql.resources("123456789012", "core", "2026-01-23", STOP, NAME, archive))[-1]
        cls.job["status"] = {"succeeded": 1}

    def test_explicit_canonical_keys_only(self):
        self.assertEqual(recovery.keys(KEYS), [("BIZINFO", "P-1"), ("MSIT", "P-1")])
        self.assertEqual(recovery.keys(["KSTARTUP:한글:'공고'"]), [("KSTARTUP", "한글:'공고'")])
        for selection in ([], KEYS * 2, ["*"], ["OTHER:x"], ["BIZINFO:"], ["BIZINFO: x"],
                          ["BIZINFO:a\nb"], ["MSIT:" + "a" * 256], ["MSIT:*"]):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                recovery.keys(selection)

    def test_rejects_wrong_instance_and_gtid_boundary(self):
        origin = STOP.split(":")[0]
        for restored, live in (([origin, 1, 0], [origin, 1]), (["copy", 1, 0], ["unrelated", 1]),
                               (["copy", 0, 0], [origin, 1]), (["copy", 1, 1], [origin, 1]),
                               (["copy", 1, 0], [origin, 0])):
            with self.subTest(restored=restored, live=live), patch.object(
                recovery, "one", side_effect=[restored, live]
            ), self.assertRaisesRegex(ValueError, "GTID boundary"):
                recovery.verify_boundary(None, None, STOP)

    def test_corrupt_projection_is_not_a_candidate(self):
        row = dict(source_code="BIZINFO", source_program_id="P-1", id="20", is_source_present="1",
                   first_seen_at="2026-01-01", last_seen_at="2026-01-02", title="공고", source_url="url",
                   categories='["교육"]', regions='["서울"]')
        key = ("BIZINFO", "P-1")
        recovery.validate(row, key)
        for change in ({"id": "0"}, {"is_source_present": "0"}, {"source_program_id": "p-1"},
                       {"title": " "}, {"last_seen_at": "2025-01-01"}, {"categories": "{}"}, {"regions": "[1]"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                recovery.validate({**row, **change}, key)

    def test_only_successful_matching_restore_is_accepted(self):
        for service, name in (("catalog", NAME), ("ops", NAME), ("core", "core-mysql")):
            with self.subTest(service=service, name=name), self.assertRaises(ValueError):
                recover_programs.recovery_pod(service, name, self.job, KEYS, None)
        for change in ("pending", "failed", "host", "gtid", "secret"):
            job = deepcopy(self.job)
            env = {e["name"]: e for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
            if change == "pending":
                job.pop("status")
            elif change == "failed":
                job["status"]["failed"] = 1
            elif change == "host":
                env["MYSQL_HOST"]["value"] = "core-mysql"
            elif change == "secret":
                env["MYSQL_ROOT_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] = "core-mysql-runtime"
            else:
                env["STOP_AFTER"]["value"] = ""
            with self.subTest(change=change), self.assertRaises(ValueError):
                recover_programs.recovery_pod("core", NAME, job, KEYS, None)

    def test_one_shot_pod_uses_pinned_shell_and_live_application_credentials(self):
        for approval in (None, "a" * 64):
            pod = recover_programs.recovery_pod("core", NAME, self.job, KEYS, approval)
            spec = pod["spec"]
            self.assertEqual(pod["metadata"]["namespace"], "govbiz-msa")
            self.assertEqual(spec["restartPolicy"], "Never")
            self.assertFalse(spec["automountServiceAccountToken"])
            self.assertNotIn("volumes", spec)
            container, = spec["containers"]
            self.assertIn("@sha256:", container["image"])
            env = {item["name"]: item for item in container["env"]}
            self.assertEqual(env["TARGET_HOST"]["value"], "core-mysql")
            self.assertEqual(env["STOP_AFTER"]["value"], STOP)
            self.assertEqual(json.loads(env["PROGRAM_KEYS"]["value"]), KEYS)
            self.assertEqual(env["APPLY_PLAN"]["value"], approval or "")
            self.assertEqual(env["MYSQL_PASSWORD"]["valueFrom"]["secretKeyRef"],
                             {"name": "core-mysql-runtime", "key": "MYSQL_PASSWORD"})
            self.assertEqual(env["MYSQL_ROOT_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"], NAME)
            self.assertNotIn("core-mysql-runtime", str(container["args"]))
            self.assertNotIn("P-1", str(container["args"]))

    def test_bad_approval_does_not_downgrade_to_preview(self):
        for token in ("", "yes", "a" * 65):
            with self.assertRaises(ValueError):
                recover_programs.recovery_pod("core", NAME, self.job, KEYS, token)

    def test_list_without_program_ids_uses_read_only_mode_and_matches_completion(self):
        for cursor, phase, logs, success in (
            ([], "Succeeded", "CANDIDATES 0 govbiz_core", True),
            (["142"], "Succeeded", 'CANDIDATE {"program": "MSIT:P-1"}\nCANDIDATES 1 govbiz_core', True),
            ([], "Succeeded", "CANDIDATES 1 govbiz_core", False),
            ([], "Succeeded", 'CANDIDATE {"program": "MSIT:P-1"}', False),
            ([], "Failed", "CANDIDATES 0 govbiz_core", False),
            ([], "Succeeded", "CANDIDATES 0 govbiz_catalog", False),
            ([], "Succeeded", "PLAN " + "a" * 64, False),
        ):
            command = ["recover_programs.py", "123456789012", "core", NAME, "--list-candidates", *cursor]
            output = io.StringIO()
            with self.subTest(logs=logs, phase=phase), patch.object(sys, "argv", command), \
                    patch.object(restore_mysql, "configure_cluster"), redirect_stdout(output), \
                    patch.object(recover_programs.b, "kube", side_effect=[
                        json.dumps(self.job), "", phase, logs, phase, ""
                    ]) as kube:
                if success:
                    recover_programs.main()
                    self.assertIn(logs, output.getvalue())
                else:
                    with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                        recover_programs.main()
                    self.assertNotIn(logs, output.getvalue())
                pod = json.loads(kube.call_args_list[1].kwargs["data"])
                env = {item["name"]: item.get("value") for item in pod["spec"]["containers"][0]["env"]}
                self.assertEqual(env["LIST_AFTER_ID"], cursor[0] if cursor else "0")
                self.assertNotIn("PROGRAM_KEYS", env)
                self.assertNotIn("APPLY_PLAN", env)

    def test_listing_cannot_select_any_program_or_authorize_writes(self):
        for extra in ([], ["--apply", "a" * 64], ["--list-candidates", "--apply", "a" * 64],
                      ["--list-candidates", "--program", KEYS[0]], ["--list-candidates", "-1"],
                      ["--list-candidates", str(2**64)]):
            command = ["recover_programs.py", "123456789012", "core", NAME, *extra]
            with self.subTest(extra=extra), patch.object(sys, "argv", command), redirect_stderr(io.StringIO()), \
                    patch.object(restore_mysql, "configure_cluster") as configure, self.assertRaises(SystemExit):
                recover_programs.main()
            configure.assert_not_called()

    def test_pod_does_not_expand_identifiers_as_secret_variables(self):
        selection = ["BIZINFO:$(MYSQL_PASSWORD)"]
        pod = recover_programs.recovery_pod("core", NAME, self.job, selection, None)
        env = pod["spec"]["containers"][0]["env"]
        encoded = next(item["value"] for item in env if item["name"] == "PROGRAM_KEYS")
        self.assertNotIn("$(", encoded)
        self.assertEqual(json.loads(encoded), selection)

    def test_requires_matching_result_and_cleans_up_only_the_new_pod(self):
        token = "a" * 64
        command = ["recover_programs.py", "123456789012", "core", NAME, "--program", KEYS[0], "--apply", token]
        result = f"RESTORED 1 govbiz_core {token}"
        for phase, logs in (("Failed", result), ("Succeeded", ""), ("Succeeded", "PLAN " + token),
                            ("Succeeded", result.replace("core", "catalog")), ("Succeeded", result)):
            with self.subTest(phase=phase, logs=logs), patch.object(sys, "argv", command), \
                    patch.object(restore_mysql, "configure_cluster"), redirect_stdout(io.StringIO()), \
                    patch.object(recover_programs.b, "kube", side_effect=[
                        json.dumps(self.job), "", phase, logs, phase, ""
                    ]) as kube:
                if phase == "Succeeded" and logs == result:
                    recover_programs.main()
                else:
                    with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                        recover_programs.main()
                calls = kube.call_args_list
                created = json.loads(calls[1].kwargs["data"])
                name = created["metadata"]["name"]
                self.assertTrue(name.startswith("recover-programs-"))
                self.assertEqual(calls[-1].args, ("-n", "govbiz-msa", "delete", "pod/" + name, "--wait=false"))

    def test_wrong_account_cannot_select_an_eks_cluster(self):
        with patch.object(recover_programs.b.gitops.release, "aws", return_value={"Account": "999999999999"}), \
                patch.object(recover_programs.b, "command") as command, self.assertRaisesRegex(ValueError, "account"):
            restore_mysql.configure_cluster("123456789012", "/unused")
        command.assert_not_called()
