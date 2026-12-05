from datetime import timedelta
from hashlib import sha256
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from .execution_spec import read_release
from .langfuse_prompts import PromptUnavailable
from .models import EvaluationPrompt, EvaluationRun

URL = "/api/v1/ops/prompts"


class EvaluationPromptTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="prompt-admin")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.versions = []
        listing = patch(
            "apps.evaluations.prompt_views.list_versions", side_effect=lambda: list(self.versions)
        )
        creating = patch(
            "apps.evaluations.prompt_views.create_version", side_effect=self.create_version
        )
        self.list_versions = listing.start()
        self.create_version_mock = creating.start()
        self.addCleanup(listing.stop)
        self.addCleanup(creating.stop)

    def create_version(self, **values):
        entry = {**values, "version": len(self.versions) + 1}
        self.versions.insert(0, entry)
        return entry

    def test_default_prompt_matches_the_pinned_release_without_langfuse(self):
        release = read_release()
        response = self.client.get(URL + "/default")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, release["default_prompt"])
        self.assertEqual(response.data["sha256"], release["generation"]["prompt_sha256"])
        self.assertEqual(
            sha256(response.data["text"].encode("utf-8")).hexdigest(), response.data["sha256"]
        )
        self.assertIn("no-store", response["Cache-Control"])
        self.list_versions.assert_not_called()

    def test_default_prompt_rejects_missing_or_mismatched_release(self):
        for release in (
            {},
            {
                "default_prompt": {"text": "수정됨", "sha256": "0" * 64},
                "generation": {"prompt_sha256": "0" * 64},
            },
            {
                "default_prompt": {"text": "원문", "sha256": sha256("원문".encode()).hexdigest()},
                "generation": {"prompt_sha256": "0" * 64},
            },
        ):
            with (
                self.subTest(release=release),
                patch("apps.evaluations.prompt_views.read_release", return_value=release),
            ):
                response = self.client.get(URL + "/default")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.data["code"], "DEFAULT_PROMPT_UNAVAILABLE")

    def test_default_prompt_requires_authentication(self):
        self.assertEqual(APIClient().get(URL + "/default").status_code, 401)

    def test_versions_preserve_exact_text_and_never_start_evaluation(self):
        text = "  공고의 근거만 사용하세요.\n출처를 인용하세요.  \n"
        first = self.client.post(URL, {"name": "기준 v1", "text": text}, format="json")
        second = self.client.post(
            URL, {"name": "기준 v2", "text": text + "검증하세요."}, format="json"
        )
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(first.data["id"], second.data["id"])
        self.assertNotEqual(first.data["sha256"], second.data["sha256"])
        self.assertEqual(first.data["text"], text)
        self.assertEqual(first.data["source"], "langfuse")
        self.assertEqual(first.data["sha256"], sha256(text.encode("utf-8")).hexdigest())
        listing = self.client.get(URL)
        self.assertEqual(listing.data["prompts"], [second.data, first.data])
        self.assertIn("no-store", listing["Cache-Control"])
        self.assertFalse(EvaluationPrompt.objects.exists())
        self.assertEqual(self.create_version_mock.call_count, 2)
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertEqual(self.client.put(URL, {}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(URL).status_code, 405)

    def test_invalid_input_is_rejected(self):
        for payload in (
            {},
            {"name": " ", "text": "내용"},
            {"name": "이름", "text": " \n"},
            {"name": "x" * 151, "text": "내용"},
            {"name": "이름", "text": "x" * 12001},
            {"name": "이름", "text": "내용\x00"},
            {"name": "이름", "text": "내용", "sha256": "위조"},
            {"name": 1, "text": "내용"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(URL, payload, format="json").status_code, 400)
        self.assertFalse(EvaluationPrompt.objects.exists())

    def test_admin_authentication_csrf_and_attribution(self):
        client = APIClient(enforce_csrf_checks=True)
        payload = {"name": "v1", "text": "근거만 사용"}
        self.assertEqual(client.get(URL).status_code, 401)
        self.assertEqual(client.post(URL, payload, format="json").status_code, 401)
        client.cookies["govbiz_session"] = "test-session"
        with patch("apps.evaluations.authentication.read_core_admin", side_effect=PermissionDenied):
            self.assertEqual(client.get(URL).status_code, 403)
        with patch(
            "apps.evaluations.authentication.read_core_admin",
            return_value={"accountId": 151, "email": "prompt@example.com", "role": "ADMIN"},
        ):
            self.assertEqual(client.get(URL).status_code, 200)
            self.assertEqual(client.post(URL, payload, format="json").status_code, 403)
            token = client.get("/api/v1/ops/session").json()["csrf_token"]
            self.assertEqual(
                client.post(
                    URL,
                    payload,
                    format="json",
                    HTTP_X_CSRFTOKEN=token,
                    HTTP_ORIGIN="https://outside.invalid",
                ).status_code,
                403,
            )
            response = client.post(URL, payload, format="json", HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["source"], "langfuse")
        self.assertFalse(EvaluationPrompt.objects.exists())

    def test_legacy_prompt_is_listed_without_overwriting_langfuse(self):
        legacy_text = "이전 프롬프트"
        legacy = EvaluationPrompt.objects.create(
            name="이전 버전",
            text=legacy_text,
            sha256=sha256(legacy_text.encode()).hexdigest(),
            created_by=self.user,
        )
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["prompts"][0]["id"], str(legacy.pk))
        self.assertEqual(response.data["prompts"][0]["source"], "legacy")
        self.create_version_mock.assert_not_called()

    def test_store_failure_is_reported_instead_of_empty_results(self):
        self.list_versions.side_effect = PromptUnavailable()
        self.create_version_mock.side_effect = PromptUnavailable()
        for response in (
            self.client.get(URL),
            self.client.post(URL, {"name": "v1", "text": "근거만 사용"}, format="json"),
        ):
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.data["code"], "PROMPT_STORE_UNAVAILABLE")
        self.assertFalse(EvaluationPrompt.objects.exists())

    def test_imported_matching_legacy_version_appears_only_once(self):
        text = "이전 프롬프트"
        legacy = EvaluationPrompt.objects.create(
            name="이전 버전",
            text=text,
            sha256=sha256(text.encode()).hexdigest(),
            created_by=self.user,
        )
        self.versions.append(
            {
                "id": str(legacy.pk),
                "name": legacy.name,
                "text": text,
                "sha256": legacy.sha256,
                "created_at": legacy.created_at.isoformat(),
                "version": 1,
            }
        )
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["prompts"]), 1)
        self.assertEqual(response.data["prompts"][0]["source"], "langfuse")

    def test_conflicting_legacy_uuid_is_reported_as_store_error(self):
        text = "이전 프롬프트"
        legacy = EvaluationPrompt.objects.create(
            name="이전 버전",
            text=text,
            sha256=sha256(text.encode()).hexdigest(),
            created_by=self.user,
        )
        base = {
            "id": str(legacy.pk),
            "name": legacy.name,
            "text": text,
            "sha256": legacy.sha256,
            "created_at": legacy.created_at.isoformat(),
            "version": 1,
        }
        for difference in (
            {"text": "서로 다른 본문", "sha256": sha256("서로 다른 본문".encode()).hexdigest()},
            {"created_at": (legacy.created_at + timedelta(seconds=1)).isoformat()},
        ):
            with self.subTest(difference=difference):
                self.versions[:] = [{**base, **difference}]
                response = self.client.get(URL)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.data["code"], "PROMPT_STORE_UNAVAILABLE")
