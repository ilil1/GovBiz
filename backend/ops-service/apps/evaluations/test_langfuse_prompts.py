import base64
import json
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4, uuid5

import httpx
from django.test import SimpleTestCase, override_settings

from . import langfuse_prompts as prompts


@override_settings(
    LANGFUSE_BASE_URL="http://langfuse:3000",
    LANGFUSE_PUBLIC_KEY="pk-lf-test",
    LANGFUSE_SECRET_KEY="sk-lf-test",
)
class LangfusePromptTests(SimpleTestCase):
    def setUp(self):
        self.identifier = str(uuid4())
        self.text = "  공고 근거만 사용하세요.\n"
        self.record = {
            "id": self.identifier,
            "name": "평가 v1",
            "text": self.text,
            "sha256": sha256(self.text.encode()).hexdigest(),
            "created_at": "2026-12-05T08:00:00+00:00",
        }
        self.calls = []

    def response(self, version=1, metadata=True):
        return {
            "type": "text",
            "name": prompts.PROMPT_NAME,
            "version": version,
            "prompt": self.text,
            "config": {
                "govbiz": {key: self.record[key] for key in ("id", "name", "sha256", "created_at")}
            }
            if metadata
            else {},
            "labels": ["latest"],
            "tags": [],
        }

    def transport(self, handler):
        client = httpx.Client

        def factory(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            self.assertFalse(kwargs["trust_env"])
            self.assertEqual(kwargs["timeout"], 5)
            return client(transport=httpx.MockTransport(handler), **kwargs)

        return patch.object(prompts.httpx, "Client", side_effect=factory)

    def list_response(self, versions):
        return {
            "data": [
                {
                    "name": prompts.PROMPT_NAME,
                    "type": "text",
                    "versions": versions,
                    "labels": ["latest"],
                    "tags": [],
                    "lastUpdatedAt": "2026-12-05T08:00:00Z",
                    "lastConfig": {},
                }
            ],
            "meta": {"page": 1, "limit": 100, "totalItems": 1, "totalPages": 1},
        }

    def test_create_uses_langfuse_sdk_and_exact_metadata_without_templates(self):
        def handler(request):
            self.calls.append(request)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/api/public/v2/prompts")
            expected_auth = base64.b64encode(b"pk-lf-test:sk-lf-test").decode()
            self.assertEqual(request.headers["authorization"], f"Basic {expected_auth}")
            body = json.loads(request.content)
            self.assertEqual(body["name"], prompts.PROMPT_NAME)
            self.assertEqual(body["prompt"], self.text)
            self.assertEqual(body["labels"], [])
            self.assertEqual(
                body["config"]["govbiz"], {k: v for k, v in self.record.items() if k != "text"}
            )
            return httpx.Response(201, json=self.response())

        with self.transport(handler):
            actual = prompts.create_version(**self.record)
        self.assertEqual(actual, {**self.record, "version": 1})
        self.assertEqual(len(self.calls), 1)

    def test_list_and_get_pin_external_versions_with_stable_ids(self):
        def handler(request):
            self.calls.append(request)
            if request.url.path == "/api/public/v2/prompts":
                return httpx.Response(200, json=self.list_response([1, 2]))
            version = int(request.url.params["version"])
            self.assertEqual(request.url.params["resolve"], "false")
            return httpx.Response(200, json=self.response(version, metadata=version == 1))

        with self.transport(handler):
            external = {
                "id": str(uuid5(prompts.PROMPT_NAMESPACE, f"{prompts.PROMPT_NAME}:2")),
                "name": "Langfuse 버전 2",
                "text": self.text,
                "sha256": self.record["sha256"],
                "created_at": "",
                "version": 2,
            }
            self.assertEqual(prompts.list_versions(), [external, {**self.record, "version": 1}])
            self.assertEqual(prompts.get_version(self.identifier), {**self.record, "version": 1})
            self.assertEqual(prompts.get_version(external["id"]), external)
            with self.assertRaises(prompts.PromptNotFound):
                prompts.get_version(str(uuid4()))
        self.assertEqual(len(self.calls), 12)

    def test_copied_metadata_or_edited_text_gets_distinct_stable_identity(self):
        for mutation in ("edited", "duplicate"):

            def handler(request, mutation=mutation):
                if request.url.path == "/api/public/v2/prompts":
                    return httpx.Response(200, json=self.list_response([1, 2]))
                version = int(request.url.params["version"])
                data = self.response(version)
                if mutation == "edited" and version == 2:
                    data["prompt"] = "변조됨"
                return httpx.Response(200, json=data)

            with self.subTest(mutation=mutation), self.transport(handler):
                newest, original = prompts.list_versions()
                self.assertEqual(original, {**self.record, "version": 1})
                self.assertEqual(
                    newest["id"], str(uuid5(prompts.PROMPT_NAMESPACE, f"{prompts.PROMPT_NAME}:2"))
                )
                self.assertEqual(newest["created_at"], "")
                expected_text = "변조됨" if mutation == "edited" else self.text
                self.assertEqual(newest["sha256"], sha256(expected_text.encode()).hexdigest())

    def test_failure_is_explicit_and_create_is_not_retried(self):
        def handler(request):
            self.calls.append(request)
            return httpx.Response(503, json={"error": "secret-server-message"})

        with self.transport(handler):
            with self.assertRaises(prompts.PromptUnavailable) as error:
                prompts.create_version(**self.record)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("secret-server-message", str(error.exception))

    def test_invalid_metadata_and_partial_version_fetch_fail_entire_list(self):
        for failure in ("metadata", "missing"):

            def handler(request, failure=failure):
                if request.url.path == "/api/public/v2/prompts":
                    return httpx.Response(200, json=self.list_response([1, 2]))
                if request.url.params["version"] == "2":
                    if failure == "missing":
                        return httpx.Response(404, json={"message": "missing"})
                    data = self.response(2)
                    data["config"]["govbiz"] = {"id": "invalid"}
                    return httpx.Response(200, json=data)
                return httpx.Response(200, json=self.response(1))

            with self.subTest(failure=failure), self.transport(handler):
                with self.assertRaises(prompts.PromptUnavailable):
                    prompts.list_versions()

    @override_settings(LANGFUSE_BASE_URL="https://user:password@example.com/")
    def test_invalid_configuration_does_not_make_network_request(self):
        with patch.object(prompts.httpx, "Client") as client:
            with self.assertRaises(prompts.PromptConfigurationError):
                prompts.list_versions()
        client.assert_not_called()
