"""Write evaluation artifacts to Ops with retry-safe byte-level integrity."""

import hashlib
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

from govbiz_evaluation_contracts.artifact_files import MAX_FILE_BYTES, MAX_RESULT_BATCH_BYTES


def save_judged_capture(output_dir, capture, artifacts):
    """DeepEval과 프롬프트 비교의 문항별 판정 결과를 저장하고 Ops에 전달한다."""
    path = output_dir / "capture.json"
    temporary = path.with_suffix(".json.partial")
    raw = (json.dumps(capture, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    temporary.write_bytes(raw)
    temporary.replace(path)
    if artifacts is not None:
        artifacts.put("capture/capture.json", raw)


class ArtifactUnavailable(RuntimeError):
    """The DB artifact service could not safely persist or read an artifact."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ArtifactClient:
    def __init__(self, request_id, flow_id, spec_hash):
        self.run_id = str(UUID(str(request_id)))
        self.flow_id = str(UUID(str(flow_id)))
        self.worker_id = str(uuid4())
        self.spec_hash = spec_hash or ""
        if self.spec_hash and not re.fullmatch(r"[a-f0-9]{64}", self.spec_hash):
            raise ArtifactUnavailable("Invalid artifact execution identity")
        endpoint = os.environ.get("LLMOPS_OPS_API_URL", "http://127.0.0.1:18001").rstrip("/")
        parsed = urlsplit(endpoint)
        self.token = os.environ.get("LLMOPS_BUDGET_TOKEN", "")
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.path or parsed.query or parsed.fragment
                or not 32 <= len(self.token) <= 256):
            raise ArtifactUnavailable("Ops artifact connection is not configured")
        self.base = endpoint + f"/internal/llmops/evaluations/{self.run_id}/"
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.digests = {}

    def _request(self, method, suffix, data=None, headers=None):
        request = Request(
            self.base + suffix, data=data, method=method,
            headers={"Authorization": "Bearer " + self.token,
                     "X-Evaluation-Flow-Id": self.flow_id,
                     "X-Evaluation-Worker-Id": self.worker_id,
                     "X-Evaluation-Spec-Sha256": self.spec_hash,
                     **(headers or {})},
        )
        try:
            with self.opener.open(request, timeout=5) as response:
                data = response.read(MAX_FILE_BYTES + 1)
                if response.status != 200 or len(data) > MAX_FILE_BYTES:
                    raise ValueError("Unexpected artifact response")
                return data
        except HTTPError as error:
            code = error.code
            error.close()
            raise ArtifactUnavailable(f"Artifact request failed ({code})") from None
        except (URLError, OSError, ValueError) as error:
            raise ArtifactUnavailable("Artifact storage is unavailable") from error

    def claim(self):
        # The executor can start before the Ops transaction stores the Prefect run ID.
        last = None
        for attempt in range(5):
            try:
                if json.loads(self._request("POST", "artifact-writer/claim", b"")) != {"accepted": True}:
                    raise ValueError("Unexpected artifact claim response")
                return
            except (ArtifactUnavailable, ValueError, json.JSONDecodeError) as error:
                last = error
                if attempt < 4:
                    time.sleep(0.5)
        raise ArtifactUnavailable("Artifact writer could not be claimed") from last

    def finish_results(self, records, comparison):
        """Reference acknowledged checkpoints and send all remaining data in one request."""
        stored = {}
        pending = {}
        for name, content in records.items():
            if not isinstance(content, bytes) or len(content) > MAX_FILE_BYTES:
                raise ArtifactUnavailable("Invalid artifact content")
            previous = self.digests.get(name)
            if previous is not None:
                stored[name] = previous
                if hashlib.sha256(content).hexdigest() == previous:
                    continue
            # Preserve the exact JSON bytes used by the evaluation manifest.
            pending[name] = content.decode("utf-8")
        raw = json.dumps(
            {"stored": stored, "records": pending, "comparison": comparison},
            ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ).encode()
        if len(raw) > MAX_RESULT_BATCH_BYTES:
            raise ArtifactUnavailable("Result batch exceeds the size limit")
        headers = {
            "Content-Type": "application/json",
            "X-Artifact-Sha256": hashlib.sha256(raw).hexdigest(),
        }
        response = self._request("POST", "artifact-writer/finish", raw, headers)
        try:
            receipt = json.loads(response)
            if not isinstance(receipt, dict) or receipt.get("accepted") is not True:
                raise ValueError("Unexpected result acknowledgement")
        except (json.JSONDecodeError, ValueError) as error:
            raise ArtifactUnavailable("Result acknowledgement is invalid") from error

    @staticmethod
    def _name(name):
        if (not isinstance(name, str) or not name or name.startswith("/") or "\\" in name
                or any(part in {"", ".", ".."} for part in name.split("/"))):
            raise ArtifactUnavailable("Invalid artifact name")
        return quote(name, safe="/")

    def get(self, target_run_id, name):
        target = str(UUID(str(target_run_id)))
        return self._request("GET", f"artifact-inputs/{target}/{self._name(name)}")

    def put(self, name, raw):
        if not isinstance(raw, bytes) or len(raw) > MAX_FILE_BYTES:
            raise ArtifactUnavailable("Invalid artifact content")
        encoded = self._name(name)
        digest = hashlib.sha256(raw).hexdigest()
        previous = self.digests.get(name)
        if previous == digest:
            return digest
        headers = {"Content-Type": "application/octet-stream", "X-Artifact-Sha256": digest}
        headers["If-Match" if previous else "If-None-Match"] = previous or "*"
        try:
            response = json.loads(self._request("PUT", f"artifacts/{encoded}", raw, headers))
            if (response.get("accepted") is not True or response.get("sha256") != digest
                    or type(response.get("version")) is not int or response["version"] < 1):
                raise ValueError("Unexpected artifact acknowledgement")
        except (json.JSONDecodeError, AttributeError, ValueError) as error:
            raise ArtifactUnavailable("Artifact acknowledgement is invalid") from error
        self.digests[name] = digest
        return digest
