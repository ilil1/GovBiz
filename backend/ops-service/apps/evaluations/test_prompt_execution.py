from datetime import timedelta
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .catalog import public_datasets
from .langfuse_prompts import PromptNotFound, PromptUnavailable
from .models import EvaluationBudget, EvaluationLegacyUsage, EvaluationPrompt, EvaluationRun
from .schedules import ScheduleBlocked, required_capacity
from .test_reviews import ReviewFixture

PROFILE_URL = "/api/v1/ops/prompt-profile"
READINESS_URL = "/api/v1/ops/evaluations/live-readiness"
RUNS_URL = "/api/v1/ops/evaluations"
DATASET = "fixed-context-e01-v1"
REFERENCE = "fixed-context-20260907-index-v1"


# 기존 고정 자료로 프롬프트 버전 및 실행 명세 계약을 검증한다.
@patch("apps.evaluations.services.require_new_dataset", new=lambda dataset_id: None)
@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_BUDGET_TOKEN="test-only-readiness-budget-token-not-for-production",
)
class PromptExecutionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="prompt-execution-admin")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        cache = patch("apps.evaluations.vector_cache.discover", return_value=None)
        cache.start()
        self.addCleanup(cache.stop)
        self.versions = {}
        creating = patch(
            "apps.evaluations.prompt_views.create_version", side_effect=self.store_version
        )
        lookup = patch(
            "apps.evaluations.langfuse_prompts.get_version", side_effect=self.get_version
        )
        self.remote_create = creating.start()
        self.remote_get = lookup.start()
        self.addCleanup(creating.stop)
        self.addCleanup(lookup.stop)
        self.model = next(row for row in public_datasets() if row["id"] == DATASET)["live_config"][
            "model"
        ]
        EvaluationBudget.objects.create(
            call_limit=100, input_token_limit=1000000, output_token_limit=200000
        )
        self.first = self.create_prompt("기준", "공고의 근거만 사용하세요.")
        self.second = self.create_prompt("후보", "공고의 근거를 자세히 설명하세요.")

    def store_version(self, **values):
        entry = {**values, "version": len(self.versions) + 1}
        self.versions[entry["id"]] = entry
        return entry

    def get_version(self, identifier):
        try:
            return self.versions[str(identifier)]
        except KeyError:
            raise PromptNotFound() from None

    def create_prompt(self, name, text):
        response = self.client.post(
            "/api/v1/ops/prompts", {"name": name, "text": text}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def profile(self, prompt):
        response = self.client.get(
            PROFILE_URL, {"dataset_id": DATASET, "model": self.model, "prompt_id": prompt["id"]}
        )
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def payload(self, prompt, request_id=None):
        return {
            "request_id": str(request_id or uuid4()),
            "dataset_id": DATASET,
            "candidate_capture_id": "new-model-response",
            "reference_capture_id": REFERENCE,
            "execution_mode": "live",
            "confirm_paid_run": True,
            **self.profile(prompt),
        }

    def test_profiles_pin_selected_text_and_readiness_rejects_another_version(self):
        first, second = self.profile(self.first), self.profile(self.second)
        self.assertNotEqual(first["execution_profile"], second["execution_profile"])
        self.assertEqual(first["live_config"]["prompt"]["id"], self.first["id"])
        self.assertEqual(first["live_config"]["prompt"]["text"], self.first["text"])
        self.assertEqual(first["live_config"]["prompt"]["version"], self.first["version"])
        self.assertEqual(
            first["live_config"]["prompt"]["sha256"],
            sha256(self.first["text"].encode()).hexdigest(),
        )
        query = {
            "dataset_id": DATASET,
            "model": self.model,
            "prompt_id": self.first["id"],
            "execution_profile": first["execution_profile"],
        }
        response = self.client.get(READINESS_URL, query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            self.client.get(READINESS_URL, {**query, "prompt_id": self.second["id"]}).status_code,
            409,
        )
        self.assertEqual(
            self.client.get(READINESS_URL, {**query, "prompt_id": str(uuid4())}).status_code,
            400,
        )
        self.assertFalse(EvaluationRun.objects.exists())

    def test_rejects_forged_or_missing_prompt_without_reservation_or_dispatch(self):
        payload = self.payload(self.first)
        for change in (
            {"text": "위조한 본문"},
            {"sha256": "0" * 64},
            {"id": str(uuid4())},
            {"name": "위조한 이름"},
            {"version": self.first["version"] + 1},
        ):
            forged = {
                **payload,
                "request_id": str(uuid4()),
                "live_config": {
                    **payload["live_config"],
                    "prompt": {**payload["live_config"]["prompt"], **change},
                },
            }
            with (
                self.subTest(change=change),
                patch("apps.evaluations.prefect_client.create_run") as dispatch,
            ):
                response = self.client.post(RUNS_URL, forged, format="json")
                self.assertEqual(response.status_code, 400, response.data)
                dispatch.assert_not_called()
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertEqual(EvaluationBudget.objects.get().allocated_calls, 0)

    def test_custom_prompt_cannot_be_used_by_scheduled_evaluations(self):
        with self.assertRaises(ScheduleBlocked) as error:
            required_capacity(self.payload(self.first))
        self.assertEqual(error.exception.code, "CUSTOM_PROMPT_SCHEDULE_UNSUPPORTED")

    def test_legacy_db_prompt_remains_selectable_until_imported(self):
        text = "기존 DB 프롬프트"
        legacy = EvaluationPrompt.objects.create(
            name="이전 버전",
            text=text,
            sha256=sha256(text.encode()).hexdigest(),
            created_by=self.user,
        )
        response = self.profile({"id": str(legacy.pk)})
        self.assertEqual(response["live_config"]["prompt"]["text"], text)
        self.assertNotIn("version", response["live_config"]["prompt"])
        self.remote_get.assert_called_with(str(legacy.pk))

    def test_imported_legacy_uuid_requires_matching_remote_content(self):
        text = "기존 DB 프롬프트"
        legacy = EvaluationPrompt.objects.create(
            name="이전 버전",
            text=text,
            sha256=sha256(text.encode()).hexdigest(),
            created_by=self.user,
        )
        self.versions[str(legacy.pk)] = {
            "id": str(legacy.pk),
            "name": legacy.name,
            "text": text,
            "sha256": legacy.sha256,
            "created_at": legacy.created_at.isoformat(),
            "version": 3,
        }
        profile = self.profile({"id": str(legacy.pk)})
        self.assertEqual(profile["live_config"]["prompt"]["version"], 3)
        original = self.versions[str(legacy.pk)]
        for difference in (
            {"text": "위조한 원격 본문", "sha256": sha256("위조한 원격 본문".encode()).hexdigest()},
            {"created_at": (legacy.created_at + timedelta(seconds=1)).isoformat()},
        ):
            with self.subTest(difference=difference):
                self.versions[str(legacy.pk)] = {**original, **difference}
                response = self.client.get(
                    PROFILE_URL,
                    {"dataset_id": DATASET, "model": self.model, "prompt_id": str(legacy.pk)},
                )
                self.assertEqual(response.status_code, 503)

    def test_remote_failure_blocks_new_profile_and_submission_without_side_effects(self):
        payload = self.payload(self.first)
        self.remote_get.side_effect = PromptUnavailable()
        response = self.client.get(
            PROFILE_URL,
            {"dataset_id": DATASET, "model": self.model, "prompt_id": self.first["id"]},
        )
        self.assertEqual(response.status_code, 503)
        with patch("apps.evaluations.prefect_client.create_run") as dispatch:
            response = self.client.post(RUNS_URL, payload, format="json")
        self.assertEqual(response.status_code, 503)
        dispatch.assert_not_called()
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertEqual(EvaluationBudget.objects.get().allocated_calls, 0)

    def test_same_request_id_cannot_change_prompt_and_accepted_spec_stays_pinned(self):
        identifier = uuid4()
        first = self.payload(self.first, identifier)
        second = self.payload(self.second, identifier)
        with patch("apps.evaluations.prefect_client.create_run", return_value=uuid4()) as dispatch:
            response = self.client.post(RUNS_URL, first, format="json")
            self.assertEqual(response.status_code, 202, response.data)
            run = EvaluationRun.objects.get(pk=identifier)
            self.assertEqual(run.live_config["prompt"]["text"], self.first["text"])
            self.assertEqual(
                run.execution_spec["generation"]["prompt_sha256"], self.first["sha256"]
            )
            self.assertEqual(
                run.execution_spec["generation"]["prompt"]["version"], self.first["version"]
            )
            self.remote_get.side_effect = PromptUnavailable()
            retry = self.client.post(RUNS_URL, first, format="json")
            self.assertEqual(retry.status_code, 200, retry.data)
            changed = self.client.post(RUNS_URL, second, format="json")
            self.assertEqual(changed.status_code, 409, changed.data)
            dispatch.assert_called_once()
        self.assertEqual(EvaluationRun.objects.count(), 1)


@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_BUDGET_TOKEN="test-only-readiness-budget-token-not-for-production",
)
@patch("apps.evaluations.services.require_new_dataset", new=lambda dataset_id: None)
class PromptBaselineTests(ReviewFixture, TestCase):
    def test_selected_prompt_compares_with_reviewed_baseline_of_same_dataset(self):
        lookup = patch(
            "apps.evaluations.langfuse_prompts.get_version", side_effect=PromptNotFound()
        )
        lookup.start()
        self.addCleanup(lookup.stop)
        review = self.promote()
        budget = EvaluationBudget.objects.create(
            call_limit=100, input_token_limit=1000000, output_token_limit=200000, allocated_calls=1
        )
        # 비교 기준으로 삼는 이전 실측의 사용량도 원장에 반영한다.
        EvaluationLegacyUsage.objects.create(
            run=self.run,
            budget=budget,
            request_id=uuid4(),
            actor="reviewer",
            reason="기준 사용량 확인",
            capture_sha256=review["capture_sha256"],
            evidence_sha256="a" * 64,
            evidence={},
            calls=1,
            input_tokens=0,
            output_tokens=0,
            before={},
            after={},
        )
        prompt_text = "주어진 근거만 사용하고 인용하세요."
        prompt = EvaluationPrompt.objects.create(
            name="새 버전",
            text=prompt_text,
            sha256=sha256(prompt_text.encode()).hexdigest(),
            created_by=self.user,
        )
        model = next(row for row in public_datasets() if row["id"] == self.dataset)["live_config"][
            "model"
        ]
        response = self.client.get(
            PROFILE_URL, {"dataset_id": self.dataset, "model": model, "prompt_id": str(prompt.pk)}
        )
        self.assertEqual(response.status_code, 200, response.data)
        payload = {
            "request_id": str(uuid4()),
            "dataset_id": self.dataset,
            "candidate_capture_id": "new-model-response",
            "reference_capture_id": f"run:{self.run.pk}",
            "baseline_version": 1,
            "execution_mode": "live",
            "confirm_paid_run": True,
            **response.data,
        }
        with patch("apps.evaluations.prefect_client.create_run", return_value=uuid4()):
            submitted = self.client.post(RUNS_URL, payload, format="json")
        self.assertEqual(submitted.status_code, 202, submitted.data)
        run = EvaluationRun.objects.get(pk=payload["request_id"])
        self.assertEqual(run.reference_config["run_id"], str(self.run.pk))
        self.assertEqual(run.reference_config["capture_sha256"], review["capture_sha256"])
        self.assertEqual(run.baseline_version, 1)
        self.assertEqual(run.execution_spec["generation"]["prompt_sha256"], prompt.sha256)
