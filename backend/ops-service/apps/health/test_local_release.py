from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import call, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from apps.evaluations.admission import change_admission, status
from apps.evaluations.models import EvaluationAdmissionChange, EvaluationRun
from apps.health.management.commands import argo_release as release

TAG = "govbiz-local/v1.100.1"


class LocalReleaseUnitTests(SimpleTestCase):
    tag = TAG

    def test_failed_runtime_check_prevents_postsync_resume(self):
        with (
            patch.object(release, "call_command", side_effect=CommandError("runtime failed")),
            patch.object(release, "resume") as resume,
            self.assertRaisesRegex(CommandError, "runtime failed"),
        ):
            release.Command().handle(phase="resume", release=self.tag)
        resume.assert_not_called()

    def test_invalid_release_never_touches_database(self):
        for value in ("main", "govbiz-local/v1.0.1", "govbiz-eks/v1.0.1", self.tag + ";env"):
            with self.subTest(value=value), self.assertRaises(CommandError):
                release.prepare(value)

    def test_changed_admission_blocks_resume(self):
        pause = SimpleNamespace(version=3, actor=release.ACTOR)
        for state in (
            SimpleNamespace(version=4, accepting=False),
            SimpleNamespace(version=3, accepting=True),
        ):
            with self.subTest(state=state), self.assertRaises(CommandError):
                release.own_pause(state, pause)

    def test_busy_run_keeps_pause_and_prevents_migration(self):
        pause = SimpleNamespace(version=3, actor=release.ACTOR)
        with (
            patch.object(release.transaction, "atomic", side_effect=nullcontext),
            patch.object(
                release, "lock_admission", return_value=SimpleNamespace(version=3, accepting=False)
            ),
            patch.object(release.EvaluationAdmissionChange.objects, "filter") as changes,
            patch.object(release.EvaluationRun.objects, "filter") as runs,
            patch.object(release, "call_command") as migration,
        ):
            changes.return_value.exists.return_value = False
            changes.return_value.first.return_value = pause
            runs.return_value.exists.return_value = True
            with self.assertRaisesRegex(CommandError, "Active evaluations"):
                release.prepare(self.tag)
            runs.assert_called_once_with(status__in=release.ACTIVE)
            migration.assert_not_called()
        self.assertEqual(set(release.ACTIVE), {"REQUESTED", "QUEUED", "RUNNING", "CANCELLING"})


class LocalReleaseDatabaseTests(TestCase):
    """CI runs these admission/audit transactions against MySQL 8.4."""

    tag = TAG
    next_tag = "govbiz-local/v1.101.1"

    def operator_change(self, accepting):
        return change_admission(
            accepting=accepting,
            expected_version=status()["version"],
            request_id=uuid4(),
            actor="operator",
            reason="maintenance",
        )

    @patch.object(release, "call_command")
    def test_open_admission_is_restored_and_postsync_replay_preserves_later_pause(self, migration):
        release.prepare(self.tag)
        self.assertFalse(status()["accepting"])
        migration.assert_called_once_with("bootstrap_ops", "--migrate")
        release.resume(self.tag)
        self.assertTrue(status()["accepting"])
        self.operator_change(False)
        release.resume(self.tag)
        self.assertFalse(status()["accepting"])
        self.assertEqual(EvaluationAdmissionChange.objects.count(), 3)

    @patch.object(release, "call_command")
    def test_manual_pause_stays_closed_across_multiple_releases(self, migration):
        self.operator_change(False)
        release.prepare(self.tag)
        release.resume(self.tag)
        release.prepare(self.next_tag)
        release.resume(self.next_tag)
        self.assertFalse(status()["accepting"])

    @patch.object(release, "call_command")
    def test_all_active_states_block_rollout_and_retry_can_drain(self, migration):
        user = get_user_model().objects.create_user(username="release-test")
        run = EvaluationRun.objects.create(dataset_id="fixture", requested_by=user)
        for state in release.ACTIVE:
            run.status = state
            run.save(update_fields=["status"])
            with (
                self.subTest(state=state),
                self.assertRaisesRegex(CommandError, "Active evaluations"),
            ):
                release.prepare(self.tag)
            self.assertFalse(status()["accepting"])
        migration.assert_not_called()
        self.assertEqual(EvaluationAdmissionChange.objects.count(), 1)
        run.status = EvaluationRun.Status.COMPLETED
        run.save(update_fields=["status"])
        release.prepare(self.tag)
        release.resume(self.tag)
        self.assertTrue(status()["accepting"])

    @patch.object(release, "call_command", side_effect=CommandError("migration failed"))
    def test_migration_failure_and_new_release_cannot_reopen_or_steal_pause(self, migration):
        with self.assertRaisesRegex(CommandError, "migration failed"):
            release.prepare(self.tag)
        self.assertFalse(status()["accepting"])
        with self.assertRaisesRegex(CommandError, "Another Argo release"):
            release.prepare(self.next_tag)
        with self.assertRaisesRegex(CommandError, "No admission pause"):
            release.resume(self.next_tag)
        self.operator_change(False)
        with self.assertRaisesRegex(CommandError, "Admission changed"):
            release.resume(self.tag)


class EksReleaseUnitTests(LocalReleaseUnitTests):
    tag = "govbiz-eks/v1.100.1"

    def test_runner_only_rejects_invalid_hook_scope(self):
        with (
            patch.object(release, "connection") as db,
            patch.object(release, "call_command") as commands,
            patch.object(release, "prepare") as prepare,
        ):
            for phase, tag, reason in (
                ("prepare", TAG, "EKS prepare"),
                ("resume", self.tag, "EKS prepare"),
            ):
                with (
                    self.subTest(phase=phase, tag=tag),
                    self.assertRaisesRegex(CommandError, reason),
                ):
                    call_command("argo_release", phase, "--release", tag, "--runner-only")
            db.introspection.table_names.assert_not_called()
            prepare.assert_not_called()
            commands.assert_not_called()

    def test_runner_only_drains_without_schema_probe_or_bootstrap(self):
        pause = SimpleNamespace(version=3, actor="eks-argo-release")
        with (
            patch.object(release, "connection") as db,
            patch.object(release.transaction, "atomic", side_effect=nullcontext),
            patch.object(
                release, "lock_admission", return_value=SimpleNamespace(version=3, accepting=False)
            ),
            patch.object(release.EvaluationAdmissionChange.objects, "filter") as changes,
            patch.object(release.EvaluationAdmissionChange.objects, "get", return_value=pause),
            patch.object(release.EvaluationRun.objects, "filter") as runs,
            patch("apps.health.schema.schema_is_ready") as check,
            patch.object(release, "call_command") as commands,
        ):
            changes.return_value.exists.return_value = False
            changes.return_value.first.return_value = pause
            runs.return_value.exists.side_effect = [True, False]
            args = ("argo_release", "prepare", "--release", self.tag, "--runner-only")
            with self.assertRaisesRegex(CommandError, "Active evaluations"):
                call_command(*args)
            call_command(*args)
            db.introspection.table_names.assert_not_called()
            check.assert_not_called()
            commands.assert_not_called()

    def test_empty_database_migrates_and_pauses_before_initializing_prompts(self):
        with (
            patch.object(release, "connection") as db,
            patch.object(release, "call_command") as run,
            patch.object(release, "prepare") as existing,
        ):
            db.introspection.table_names.return_value = []
            release.Command().handle(phase="prepare", release=self.tag)
        existing.assert_not_called()
        self.assertEqual(
            run.call_args_list,
            [
                call(
                    "migrate_deployment",
                    pause_request_id=str(release.identity(self.tag)[0]),
                    pause_actor="eks-argo-release",
                    pause_reason=self.tag,
                ),
                call("bootstrap_ops"),
            ],
        )

    def test_nonempty_database_keeps_normal_release_protection(self):
        with (
            patch.object(release, "connection") as db,
            patch.object(release, "call_command") as run,
            patch.object(release, "prepare") as existing,
        ):
            db.introspection.table_names.return_value = ["django_migrations"]
            release.Command().handle(phase="prepare", release=self.tag)
        existing.assert_called_once_with(self.tag, runner_only=False)
        run.assert_not_called()


class EksReleaseDatabaseTests(LocalReleaseDatabaseTests):
    tag = "govbiz-eks/v1.100.1"
    next_tag = "govbiz-eks/v1.101.1"

    @patch.object(release, "call_command")
    def test_ops_recovery_drains_without_migrating_then_restores_only_its_pause(self, commands):
        for accepting, tag in ((True, self.tag), (False, self.next_tag)):
            if not accepting:
                self.operator_change(False)
            commands.reset_mock()
            commands.side_effect = CommandError("deployment failed")
            with self.assertRaisesRegex(CommandError, "deployment failed"):
                call_command("argo_release", "prepare", "--release", tag)
            paused = status()
            self.assertFalse(paused["accepting"])
            call_command("argo_release", "prepare", "--release", tag, "--runner-only")
            commands.assert_called_once_with("bootstrap_ops", "--migrate")
            self.assertEqual(status(), paused)
            commands.side_effect = CommandError("runtime failed")
            with self.assertRaisesRegex(CommandError, "runtime failed"):
                call_command("argo_release", "resume", "--release", tag)
            self.assertEqual(status(), paused)
            commands.side_effect = None
            call_command("argo_release", "resume", "--release", tag)
            self.assertEqual(status()["accepting"], accepting)
            self.assertEqual(status()["version"], paused["version"] + 1)

    @patch.object(release, "call_command")
    def test_runner_rollback_reuses_original_pause_and_preserves_maintenance(self, commands):
        for accepting, tag in ((True, self.tag), (False, self.next_tag)):
            if not accepting:
                self.operator_change(False)
            args = ("argo_release", "prepare", "--release", tag, "--runner-only")
            call_command(*args)
            paused = status()
            commands.side_effect = CommandError("runtime failed")
            with self.assertRaisesRegex(CommandError, "runtime failed"):
                call_command("argo_release", "resume", "--release", tag)
            commands.side_effect = None
            # The recovery Git tag is new, but both Jobs retain the original admission ID.
            call_command(*args)
            self.assertEqual(status(), paused)
            call_command("argo_release", "resume", "--release", tag)
            self.assertEqual(status()["accepting"], accepting)
            self.assertEqual(status()["version"], paused["version"] + 1)
        self.assertEqual(commands.call_args_list, [call("check_evaluation_runtime")] * 4)

    @patch.object(release, "call_command")
    def test_runner_rollback_cannot_override_operator_change(self, commands):
        args = ("argo_release", "prepare", "--release", self.tag, "--runner-only")
        call_command(*args)
        self.operator_change(False)
        paused = status()
        with self.assertRaisesRegex(CommandError, "Admission changed"):
            call_command(*args)
        with self.assertRaisesRegex(CommandError, "Admission changed"):
            call_command("argo_release", "resume", "--release", self.tag)
        self.assertEqual(status(), paused)
        commands.assert_called_once_with("check_evaluation_runtime")

    @patch.object(release, "call_command")
    def test_eks_release_has_separate_audit_identity(self, migration):
        release.prepare(self.tag)
        self.assertEqual(EvaluationAdmissionChange.objects.get().actor, "eks-argo-release")
        with self.assertRaisesRegex(CommandError, "Another Argo release"):
            release.prepare(TAG)
        release.resume(self.tag)
        self.assertTrue(status()["accepting"])

    @patch.object(release, "call_command")
    def test_runner_retry_keeps_pause_until_postsync_checks_pass(self, commands):
        args = ("argo_release", "prepare", "--release", self.tag, "--runner-only")
        user = get_user_model().objects.create_user(username="runner-release-test")
        run = EvaluationRun.objects.create(
            dataset_id="fixture", requested_by=user, status=EvaluationRun.Status.RUNNING
        )
        with self.assertRaisesRegex(CommandError, "Active evaluations"):
            call_command(*args)
        self.assertFalse(status()["accepting"])
        run.status = EvaluationRun.Status.COMPLETED
        run.save(update_fields=["status"])
        call_command(*args)
        self.assertEqual(EvaluationAdmissionChange.objects.count(), 1)
        commands.assert_not_called()
        commands.side_effect = CommandError("runtime failed")
        with self.assertRaisesRegex(CommandError, "runtime failed"):
            call_command("argo_release", "resume", "--release", self.tag)
        self.assertFalse(status()["accepting"])
        commands.side_effect = None
        call_command("argo_release", "resume", "--release", self.tag)
        self.assertEqual(commands.call_args_list, [call("check_evaluation_runtime")] * 2)
        self.assertTrue(status()["accepting"])
