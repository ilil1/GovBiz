"""Explicit trace submission. No import-time configuration or external dependencies."""

import json
import uuid
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class LLMOps:
    def __init__(self, base_url, api_key, timeout=4):
        parsed = urlsplit(base_url)
        if (
            not parsed.hostname
            or parsed.username
            or parsed.query
            or parsed.fragment
            or not api_key
        ):
            raise ValueError("Invalid URL or key")
        if parsed.scheme != "https" and not (
            parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("HTTPS required outside loopback")
        self._url = base_url.rstrip("/") + "/api/v1/traces"
        self._key = api_key
        self._timeout = timeout

    def trace(
        self,
        *,
        operation,
        model,
        latency_ms,
        input_tokens,
        output_tokens,
        failed=False,
        event_id=None,
        content=None,
    ):
        payload = {
            "operation": operation,
            "model": model,
            "latency_ms": latency_ms,
            "failed": failed,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "event_id": str(event_id or uuid.uuid4()),
        }
        if content is not None:
            payload["content"] = content
        req = Request(
            self._url,
            data=json.dumps(payload, ensure_ascii=False).encode(),
            headers={
                "Authorization": "Bearer " + self._key,
                "Content-Type": "application/json",
            },
        )
        with build_opener(NoRedirect).open(req, timeout=self._timeout) as res:
            return json.load(res)
