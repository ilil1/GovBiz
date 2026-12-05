from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase

from . import langfuse_prompts
from .management.commands.import_evaluation_prompts import LOCK_NAME, import_lock

MODULE = "apps.evaluations.management.commands.import_evaluation_prompts"


class ImportEvaluationPromptsTests(SimpleTestCase):
    def setUp(self):
        text = "  공고의 근거만 사용하세요.\n한글과 공백 보존  "
        self.prompt = SimpleNamespace(
            pk=uuid4(),
            name="이전 지침 v1",
            text=text,
            sha256=sha256(text.encode("utf-8")).hexdigest(),
            created_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        )
        self.snapshot = {
            "id": str(self.prompt.pk),
            "name": self.prompt.name,
            "text": text,
            "sha256": self.prompt.sha256,
            "created_at": self.prompt.created_at.isoformat(),
        }

        def start(target, **kwargs):
            patcher = patch(f"{MODULE}.{target}", **kwargs)
            self.addCleanup(patcher.stop)
            return patcher.start()

        self.model = start("EvaluationPrompt")
        self.model.objects.all.return_value.order_by.return_value = [self.prompt]
        self.lock = start("import_lock", side_effect=nullcontext)
        self.list_versions = start("langfuse_prompts.list_versions")
        self.create = start("langfuse_prompts.create_version")

    def run_import(self, *, apply=False):
        output = StringIO()
        call_command("import_evaluation_prompts", apply=apply, stdout=output)
        return output.getvalue()

    def test_preview_does_not_write_or_lock(self):
        self.list_versions.return_value = []
        self.assertIn("이관 대상 1건", self.run_import())
        self.create.assert_not_called()
        self.lock.assert_not_called()

    def test_import_preserves_identity_body_hash_and_timestamp(self):
        self.list_versions.return_value = []
        self.create.return_value = {**self.snapshot, "version": 1}
        self.assertIn("새로 이관 1건", self.run_import(apply=True))
        self.create.assert_called_once_with(**self.snapshot)
        self.lock.assert_called_once()
        self.model.objects.create.assert_not_called()
        self.model.objects.filter.assert_not_called()

    def test_already_imported_marker_is_not_created_again(self):
        self.list_versions.return_value = [{**self.snapshot, "version": 4}]
        self.assertIn("새로 이관 0건", self.run_import(apply=True))
        self.create.assert_not_called()

    def test_conflicting_or_duplicate_markers_abort_before_writes(self):
        for versions in (
            [{**self.snapshot, "text": "다른 본문", "version": 1}],
            [{**self.snapshot, "version": 1}, {**self.snapshot, "version": 2}],
            [{**self.snapshot, "created_at": "2026-01-03T03:04:05+00:00", "version": 1}],
        ):
            with self.subTest(versions=versions):
                self.list_versions.return_value = versions
                with self.assertRaises(CommandError):
                    self.run_import(apply=True)
                self.create.assert_not_called()

    def test_corrupted_legacy_hash_aborts_before_remote_access(self):
        self.prompt.sha256 = "0" * 64
        with self.assertRaises(CommandError):
            self.run_import(apply=True)
        self.list_versions.assert_not_called()
        self.create.assert_not_called()

    def test_lost_create_response_is_confirmed_without_second_write(self):
        self.list_versions.side_effect = [[], [{**self.snapshot, "version": 1}]]
        self.create.side_effect = langfuse_prompts.PromptUnavailable()
        self.assertIn("새로 이관 1건", self.run_import(apply=True))
        self.create.assert_called_once_with(**self.snapshot)

    def test_unconfirmed_create_is_not_retried(self):
        self.list_versions.side_effect = [[], []]
        self.create.side_effect = langfuse_prompts.PromptUnavailable()
        with self.assertRaisesMessage(CommandError, "생성 결과가 불확실"):
            self.run_import(apply=True)
        self.create.assert_called_once()

    def test_list_failure_aborts_without_creating(self):
        self.list_versions.side_effect = langfuse_prompts.PromptUnavailable()
        with self.assertRaisesMessage(CommandError, "확인할 수 없습니다"):
            self.run_import(apply=True)
        self.create.assert_not_called()


class ImportLockTests(SimpleTestCase):
    def test_mysql_advisory_lock_is_released_when_work_fails(self):
        connection = MagicMock(vendor="mysql")
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (1,)
        with patch(f"{MODULE}.connection", connection), self.assertRaisesRegex(ValueError, "error"):
            with import_lock():
                raise ValueError("error")
        self.assertEqual(
            cursor.execute.call_args_list,
            [
                call("SELECT GET_LOCK(%s, 0)", [LOCK_NAME]),
                call("SELECT RELEASE_LOCK(%s)", [LOCK_NAME]),
            ],
        )

    def test_concurrent_import_stops_before_work(self):
        connection = MagicMock(vendor="mysql")
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (0,)
        with (
            patch(f"{MODULE}.connection", connection),
            self.assertRaisesMessage(CommandError, "다른 프롬프트 이관"),
        ):
            with import_lock():
                self.fail("work must not run without the lock")


class ImportLockDatabaseTests(TransactionTestCase):
    def test_mysql_lock_belongs_to_this_connection_and_is_released(self):
        with import_lock():
            with connection.cursor() as cursor:
                cursor.execute("SELECT IS_USED_LOCK(%s) = CONNECTION_ID()", [LOCK_NAME])
                self.assertEqual(cursor.fetchone()[0], 1)
        with connection.cursor() as cursor:
            cursor.execute("SELECT IS_USED_LOCK(%s)", [LOCK_NAME])
            self.assertIsNone(cursor.fetchone()[0])
