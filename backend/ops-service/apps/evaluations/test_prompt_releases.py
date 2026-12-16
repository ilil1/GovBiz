"""실제 승인 절차와 Langfuse SDK를 사용하고 외부 HTTP 전송만 대체한다."""

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import StringIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import httpx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings

from . import langfuse_prompts
from .execution_spec import digest, make_spec, read_release
from .langfuse_prompts import PromptUnavailable
from .prompt_releases import ensure_default_prompt, scheduled_prompt
from .test_reviews import ReviewFixture

URL = "/api/v1/ops/prompts/production"
NAME = "govbiz-evidence-serving-development"


@override_settings(
    LANGFUSE_BASE_URL="http://langfuse:3000",
    LANGFUSE_PUBLIC_KEY="pk-lf-test",
    LANGFUSE_SECRET_KEY="sk-lf-test",
    LANGFUSE_ENVIRONMENT="development",
    LLMOPS_PROMPT_RELEASES_ENABLED=True,
)
class PromptReleaseTests(ReviewFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.releases = []
        self.offline = False
        self.urls = []
        client = httpx.Client
        transport = httpx.MockTransport(self.respond)
        mock_client = patch.object(
            langfuse_prompts.httpx,
            "Client",
            side_effect=lambda **kw: client(transport=transport, **kw),
        )
        mock_client.start()
        self.addCleanup(mock_client.stop)
        self.pin(self.run, 3)

    def respond(self, request):
        self.urls.append(request.url)
        if self.offline:
            return httpx.Response(503, json={"message": "unavailable"})
        if request.method == "POST":
            body = json.loads(request.content)
            self.assertEqual(body["name"], NAME)
            self.assertEqual(body["labels"], ["production"])
            self.releases.append({**body, "version": len(self.releases) + 1, "tags": []})
            return httpx.Response(200, json=self.releases[-1])
        if request.url.path == "/api/public/v2/prompts":
            return httpx.Response(
                200,
                json={
                    "data": [],
                    "meta": {
                        "page": 1,
                        "limit": 100,
                        "totalItems": len(self.releases),
                        "totalPages": 0,
                    },
                },
            )
        self.assertEqual(request.url.path, "/api/public/v2/prompts/" + NAME)
        if "version" not in request.url.params:
            self.assertEqual(request.url.params["label"], "production")
        active = next(
            (r["version"] for r in reversed(self.releases) if "production" in r["labels"]), 0
        )
        index = int(request.url.params.get("version", active))
        if not 1 <= index <= len(self.releases):
            return httpx.Response(404, json={"message": "Not found"})
        return httpx.Response(200, json=self.releases[index - 1])

    def pin(self, run, version):
        text = f"공고 원문 기준으로 답변하세요. 버전 {version}"
        prompt = {
            "id": str(uuid4()),
            "name": f"지원 대상 {version}",
            "text": text,
            "sha256": sha256(text.encode()).hexdigest(),
            "version": version,
        }
        run.live_config["prompt"] = prompt
        spec = make_spec(
            read_release(),
            run.dataset_id,
            "live",
            run.live_config,
            run.candidate_capture_id,
            run.reference_capture_id,
        )
        run.execution_spec = spec
        run.execution_spec_sha256 = digest(spec)
        run.save()
        folder = self.root / str(run.id)

        def edit(path, **values):
            original = json.loads((folder / path).read_bytes())
            (folder / path).write_text(json.dumps({**original, **values}))
            return sha256((folder / path).read_bytes()).hexdigest()

        edit(
            "request.json",
            execution_spec=spec,
            execution_spec_sha256=digest(spec),
            live_config=run.live_config,
        )
        generation = spec["generation"]
        capture_hash = edit(
            "capture/capture.json",
            scope=spec["evaluation_scope"],
            promptSha256=prompt["sha256"],
            runnerSha256=generation["files"]["evaluation/support-program-evidence/evaluate.py"],
            modelTimeoutSeconds=generation["settings"]["model_timeout_seconds"],
            runTimeoutSeconds=generation["settings"]["run_timeout_seconds"],
        )
        comparison = json.loads((folder / "evaluation/comparison.json").read_bytes())
        comparison["candidate_execution"]["capture_sha256"] = capture_hash
        comparison_hash = edit("evaluation/comparison.json", **comparison)
        manifest = json.loads((folder / "evaluation/manifest.json").read_bytes())
        manifest["artifact_sha256"]["comparison.json"] = comparison_hash
        edit(
            "evaluation/manifest.json",
            execution_spec_sha256=digest(spec),
            scope=spec["evaluation_scope"],
            evaluator_version=spec["evaluation"]["version"],
            capture_sha256=capture_hash,
            artifact_sha256=manifest["artifact_sha256"],
        )

    def apply_prompt(self, run, review_id, expected=0, **changes):
        return self.client.post(
            URL,
            {
                "environment": "development",
                "expected_version": expected,
                "run_id": str(run.pk),
                "review_id": review_id,
                "reason": "지원 대상 누락 보완",
                "target_sha256": run.live_config["prompt"]["sha256"],
                **changes,
            },
            format="json",
        )

    def restore(self, current, target):
        return self.client.post(
            URL,
            {
                "environment": "development",
                "expected_version": current,
                "reason": "기존 응답 복원",
                "restore_version": target["version"],
                "target_sha256": target["sha256"],
            },
            format="json",
        )

    def publish_direct(
        self, expected=0, text="인용한 공고의 지원 대상과 기한을 알려주세요.", **changes
    ):
        return self.client.post(
            URL,
            {
                "environment": "development",
                "expected_version": expected,
                "direct_prompt": {"name": "  지원 대상 안내  ", "text": text},
                "reason": "  변경된 접수 조건 반영  ",
                **changes,
            },
            format="json",
        )

    def test_direct_create_edit_and_restore_keep_history_without_an_approval(self):
        first = self.publish_direct().json()["release"]
        self.assertEqual(first["version"], 1)
        self.assertEqual(first["source"], "direct")
        self.assertEqual(first["name"], "지원 대상 안내")
        self.assertEqual(first["actor"], self.user.get_username())
        self.assertEqual(first["reason"], "변경된 접수 조건 반영")
        self.assertEqual(first["sha256"], sha256(first["text"].encode()).hexdigest())
        for key in ("run_id", "review_id", "evaluation_version", "source_prompt_id"):
            self.assertIsNone(first[key])
        current, created = ensure_default_prompt()
        self.assertFalse(created)
        self.assertEqual(current["text"], first["text"])
        edited = self.publish_direct(1, "대상을 명시하세요.\n근거도 인용하세요.").json()["release"]
        self.assertEqual(edited["version"], 2)
        self.assertEqual(edited["previous_prompt_id"], first["prompt_id"])
        self.assertEqual(self.client.get(URL + "?version=1").json()["release"], first)
        self.assertEqual(scheduled_prompt()["text"], edited["text"])
        restored = self.restore(2, first).json()["release"]
        self.assertEqual(restored["source"], "direct")
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["restored_version"], 1)
        self.assertIsNone(restored["run_id"])
        self.assertEqual(scheduled_prompt()["text"], first["text"])
        default = self.client.get(URL + "?version=0").json()["release"]
        self.assertEqual(self.restore(3, default).json()["release"]["source"], "default")

    def test_direct_change_and_reviewed_change_keep_separate_sources(self):
        self.assertEqual(ensure_default_prompt()[0]["source"], "default")
        direct = self.publish_direct(1).json()["release"]
        self.assertEqual(direct["source"], "direct")
        approval = self.review().json()["reviews"][0]["id"]
        approved = self.apply_prompt(self.run, approval, expected=2).json()["release"]
        self.assertEqual(approved["source"], "evaluation")
        self.assertEqual(approved["run_id"], str(self.run.pk))
        self.assertEqual(self.restore(3, direct).json()["release"]["source"], "direct")

    def test_direct_change_rejects_invalid_content_mixed_actions_stale_or_same_version(self):
        for changes in (
            {"reason": " "},
            {"reason": "가" * 301},
            {"text": " "},
            {"text": "가" * 12001},
            {"text": "지시문\x00"},
            {"direct_prompt": {"name": " ", "text": "본문"}},
            {"direct_prompt": {"name": "가" * 151, "text": "본문"}},
            {"direct_prompt": {"name": "제목", "text": "본문", "actor": "다른 사용자"}},
            {"run_id": str(self.run.pk), "review_id": 1, "target_sha256": "a" * 64},
            {"restore_version": 0, "target_sha256": "a" * 64},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.publish_direct(**changes).status_code, 400)
        self.assertEqual(self.publish_direct(environment="production").status_code, 409)
        self.assertFalse(self.urls)
        self.assertEqual(self.publish_direct().status_code, 200)
        self.assertEqual(self.publish_direct(0, "다른 본문").status_code, 409)
        self.assertEqual(self.publish_direct(1).status_code, 409)
        self.client.force_authenticate(user=None)
        self.assertIn(self.publish_direct(1, "다른 본문").status_code, (401, 403))
        self.assertEqual(len(self.releases), 1)

    def register_default(self, fingerprint, environment="development"):
        call_command(
            "register_default_prompt",
            environment=environment,
            expected_sha256=fingerprint,
            actor="test-operator",
            stdout=StringIO(),
        )

    def test_bootstrap_registers_once_and_keeps_the_approved_version_on_redeploy(self):
        default = self.client.get(URL).json()["release"]
        output = StringIO()
        call_command("bootstrap_ops", stdout=output)
        initial = self.client.get(URL).json()["release"]
        self.assertEqual(initial["version"], 1)
        self.assertEqual(initial["prompt_id"], scheduled_prompt()["id"])
        self.assertIsNone(initial["source_prompt_id"])
        self.assertIsNone(initial["previous_prompt_id"])
        self.assertEqual(initial["text"], default["text"])
        self.assertEqual(initial["actor"], "ops-bootstrap")
        self.assertEqual(self.releases[0]["config"]["govbiz_release"]["source"], "initial_default")
        self.assertEqual(scheduled_prompt()["sha256"], default["sha256"])
        call_command("bootstrap_ops", stdout=output)
        self.assertEqual(len(self.releases), 1)
        approval = self.review().json()["reviews"][0]["id"]
        self.assertEqual(self.apply_prompt(self.run, approval, expected=1).status_code, 200)
        with patch("apps.evaluations.prompt_releases.default_prompt", side_effect=AssertionError):
            call_command("bootstrap_ops", stdout=output)
        self.assertEqual(len(self.releases), 2)
        self.assertEqual(scheduled_prompt()["version"], 2)
        self.assertIn("v1 최초 등록", output.getvalue())
        self.assertIn("v2 유지", output.getvalue())
        self.assertNotIn(default["text"], output.getvalue())

    def test_simultaneous_bootstraps_share_one_initial_release(self):
        ready = Barrier(2, timeout=10)

        def bootstrap():
            try:
                ready.wait()
                release, created = ensure_default_prompt()
                return release["version"], created
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(bootstrap) for _ in range(2)]
            self.assertCountEqual([task.result() for task in attempts], [(1, True), (1, False)])
        self.assertEqual(len(self.releases), 1)

    def test_bootstrap_never_creates_on_outage_or_missing_production_label(self):
        self.offline = True
        with self.assertRaises(CommandError):
            call_command("bootstrap_ops", stdout=StringIO())
        self.assertFalse(self.releases)
        self.offline = False
        call_command("bootstrap_ops", stdout=StringIO())
        self.releases[0]["labels"] = ["latest"]
        with self.assertRaises(CommandError):
            call_command("bootstrap_ops", stdout=StringIO())
        self.assertEqual(len(self.releases), 1)

    def test_bootstrap_runs_after_database_preparation_and_skips_disabled_projects(self):
        with patch("apps.health.management.commands.bootstrap_ops.call_command") as prepare:
            prepare.side_effect = CommandError("migration failed")
            with self.assertRaises(CommandError):
                call_command("bootstrap_ops", "--migrate", stdout=StringIO())
            self.assertEqual(prepare.call_args.args, ("migrate_deployment",))
            self.assertFalse(self.urls)
            prepare.side_effect = None
            with self.settings(LLMOPS_PROMPT_RELEASES_ENABLED=False):
                call_command("bootstrap_ops", "--local-reviews", stdout=StringIO())
            self.assertEqual(
                prepare.call_args.args, ("bootstrap_local_reviews", "--allow-schema-only")
            )
            self.assertFalse(self.urls)
            call_command("bootstrap_ops", "--local-reviews", stdout=StringIO())
            call_command("bootstrap_ops", "--migrate", stdout=StringIO())
            self.assertEqual(len(self.releases), 1)

    def test_register_default_once_then_approve_and_restore_the_first_version(self):
        default = self.client.get(URL).json()["release"]
        self.register_default(default["sha256"])
        initial = self.client.get(URL).json()["release"]
        self.assertEqual(initial["version"], 1)
        self.assertEqual(initial["previous_version"], 0)
        self.assertEqual(initial["text"], default["text"])
        self.assertEqual(initial["actor"], "test-operator")
        for key in ("run_id", "review_id", "evaluation_version", "restored_version"):
            self.assertIsNone(initial[key])
        self.assertEqual(scheduled_prompt()["version"], 1)
        self.assertEqual(scheduled_prompt()["text"], default["text"])
        with self.assertRaises(CommandError):
            self.register_default(default["sha256"])
        self.assertEqual(len(self.releases), 1)
        self.assertEqual(self.apply_prompt(self.run, 1, expected=1).status_code, 409)
        approval = self.review().json()["reviews"][0]["id"]
        self.assertEqual(self.apply_prompt(self.run, approval, expected=1).status_code, 200)
        restored = self.restore(2, initial).json()["release"]
        self.assertEqual(restored["restored_version"], 1)
        self.assertEqual(scheduled_prompt()["version"], 3)
        self.assertEqual(scheduled_prompt()["text"], default["text"])

    def test_initial_registration_requires_matching_environment_hash_and_empty_history(self):
        default = self.client.get(URL).json()["release"]
        with self.assertRaises(CommandError):
            self.register_default(default["sha256"], "production")
        with self.assertRaises(CommandError):
            self.register_default("0" * 64)
        with self.settings(LLMOPS_PROMPT_RELEASES_ENABLED=False), self.assertRaises(CommandError):
            self.register_default(default["sha256"])
        self.assertFalse(self.releases)
        self.register_default(default["sha256"])
        self.releases[0]["labels"] = ["latest"]
        with self.assertRaises(CommandError):
            self.register_default(default["sha256"])
        self.assertEqual(len(self.releases), 1)
        self.releases[0]["labels"] = ["production"]
        self.releases[0]["version"] = 2
        self.assertEqual(self.client.get(URL).status_code, 503)
        self.releases[0]["version"] = 1
        del self.releases[0]["config"]["govbiz_release"]["source"]
        self.assertEqual(self.client.get(URL).status_code, 503)

    def test_approved_versions_restore_and_default_are_new_immutable_releases(self):
        default = self.client.get(URL).json()["release"]
        self.assertEqual(default["version"], 0)
        self.assertIsNone(default["prompt_id"])
        self.assertIsNone(default["source_prompt_id"])
        self.assertIsNone(scheduled_prompt())
        approval = self.review().json()["reviews"][0]["id"]
        first = self.apply_prompt(self.run, approval)
        self.assertEqual(first.status_code, 200, first.content)
        live = first.json()["release"]
        self.assertEqual(live["evaluation_version"], 3)
        snapshot = scheduled_prompt()
        self.assertEqual(snapshot["version"], 1)
        self.assertEqual(snapshot["text"], live["text"])
        self.assertEqual(snapshot["sha256"], live["sha256"])
        self.assertNotEqual(snapshot["id"], self.run.live_config["prompt"]["id"])
        self.assertEqual(live["prompt_id"], snapshot["id"])
        self.assertEqual(live["source_prompt_id"], self.run.live_config["prompt"]["id"])
        self.assertIsNone(live["previous_prompt_id"])
        self.assertIsNone(live["restored_prompt_id"])
        self.assertEqual(live["text"], self.run.live_config["prompt"]["text"])
        self.assertEqual(self.client.get(URL).json()["release"], live)
        self.assertEqual(self.apply_prompt(self.run, approval).status_code, 409)
        second = self.completed_run()
        self.pin(second, 7)
        approval = self.review(url=f"/api/v1/ops/evaluations/{second.pk}").json()["reviews"][0][
            "id"
        ]
        changed = self.apply_prompt(second, approval, 1)
        self.assertEqual(changed.status_code, 200)
        current = changed.json()["release"]
        self.assertEqual(current["previous_prompt_id"], live["prompt_id"])
        self.assertEqual(current["source_prompt_id"], second.live_config["prompt"]["id"])
        self.assertEqual(self.client.get(URL + "?version=1").json()["release"], live)
        restored = self.restore(2, live).json()["release"]
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["previous_version"], 2)
        self.assertEqual(restored["restored_version"], 1)
        self.assertEqual(restored["text"], live["text"])
        self.assertEqual(restored["actor"], self.user.get_username())
        restored_prompt = scheduled_prompt()
        self.assertEqual(restored_prompt["text"], snapshot["text"])
        self.assertEqual(restored_prompt["version"], 3)
        self.assertNotEqual(restored_prompt["id"], snapshot["id"])
        self.assertEqual(restored["prompt_id"], restored_prompt["id"])
        self.assertEqual(restored["source_prompt_id"], live["source_prompt_id"])
        self.assertEqual(restored["previous_prompt_id"], current["prompt_id"])
        self.assertEqual(restored["restored_prompt_id"], live["prompt_id"])
        self.assertEqual(self.restore(2, default).status_code, 409)
        reset = self.restore(3, default).json()["release"]
        self.assertEqual(reset["text"], default["text"])
        self.assertEqual(reset["version"], 4)
        self.assertIsNone(reset["restored_prompt_id"])
        self.assertIsNone(reset["source_prompt_id"])
        self.assertEqual(scheduled_prompt()["version"], 4)
        self.assertEqual(scheduled_prompt()["text"], default["text"])
        self.assertEqual(len(self.releases), 4)

    def test_missing_or_mismatched_evaluation_is_not_reported_as_the_source(self):
        approval = self.review().json()["reviews"][0]["id"]
        live = self.apply_prompt(self.run, approval).json()["release"]
        meta = self.releases[0]["config"]["govbiz_release"]
        for changes in ({"run_id": str(uuid4())}, {"evaluation_version": 17}):
            with self.subTest(changes=changes), patch.dict(meta, changes):
                release = self.client.get(URL).json()["release"]
                self.assertIsNone(release["source_prompt_id"])
                self.assertEqual(release["prompt_id"], live["prompt_id"])
        self.pin(self.run, 4)
        with patch.dict(meta, {"evaluation_version": 4}):
            self.assertIsNone(self.client.get(URL).json()["release"]["source_prompt_id"])

    def test_unapproved_revoked_altered_and_stale_changes_never_publish(self):
        self.assertEqual(self.apply_prompt(self.run, 1).status_code, 409)
        review_id = self.review().json()["reviews"][0]["id"]
        for data, code in (
            ({"text": "변경"}, 400),
            ({"reason": " "}, 400),
            ({"target_sha256": "0" * 64}, 409),
            ({"environment": "production"}, 409),
            ({"restore_version": 0}, 400),
        ):
            self.assertEqual(self.apply_prompt(self.run, review_id, **data).status_code, code)
        self.assertEqual(self.apply_prompt(self.run, review_id + 1).status_code, 409)
        self.assertEqual(self.review("CHANGES_REQUESTED").status_code, 200)
        self.assertEqual(self.apply_prompt(self.run, review_id).status_code, 409)
        self.assertFalse(self.releases)

    def test_broken_store_is_not_an_unpublished_prompt(self):
        self.offline = True
        self.assertEqual(self.client.get(URL).status_code, 503)
        self.assertEqual(len(self.urls), 1)
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get(URL).status_code, (401, 403))

    @override_settings(LLMOPS_PROMPT_RELEASES_ENABLED=False)
    def test_tracing_only_environment_does_not_read_or_change_prompts(self):
        self.assertEqual(self.client.get(URL).json()["code"], "PROMPT_RELEASES_DISABLED")
        self.assertEqual(self.apply_prompt(self.run, 1).status_code, 409)
        self.assertIsNone(scheduled_prompt())
        self.assertFalse(self.urls)

    def test_rollback_skips_unpublished_versions_and_rejects_missing_label(self):
        default = self.client.get(URL).json()["release"]
        approval = self.review().json()["reviews"][0]["id"]
        first = self.apply_prompt(self.run, approval).json()["release"]
        self.releases.append({**self.releases[0], "version": 2, "labels": ["latest"]})
        self.assertEqual(self.restore(1, default).json()["release"]["version"], 3)
        self.assertEqual(self.restore(3, {**first, "version": 2}).status_code, 409)
        self.assertEqual(self.restore(3, first).json()["release"]["version"], 4)
        for item in self.releases:
            item["labels"] = []
        self.assertEqual(self.client.get(URL).status_code, 503)
        with self.assertRaises(PromptUnavailable):
            scheduled_prompt()
