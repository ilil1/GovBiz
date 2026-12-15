"""Langfuse에 평가용 지시문 버전을 저장하고 원문 무결성을 확인한다."""

import re
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID, uuid5

import httpx
from django.conf import settings
from langfuse.api import LangfuseAPI
from langfuse.api.prompts import CreateTextPromptRequest

PROMPT_NAME = "govbiz-evidence-evaluation"
PAGE_SIZE = 100
MAX_PAGES = 100
REQUEST_OPTIONS = {"max_retries": 0}
PROMPT_NAMESPACE = UUID("264ba868-13f5-56ed-9b2e-c6d4d3963cc4")


class PromptUnavailable(Exception):
    """프롬프트 저장소에 접근할 수 없거나 저장된 내용이 유효하지 않다."""


class PromptConfigurationError(PromptUnavailable):
    """Langfuse 접속 설정이 누락되었거나 안전하지 않다."""


class PromptNotFound(Exception):
    """선택한 평가용 프롬프트 버전이 없다."""


@contextmanager
def prompt_api():
    base = settings.LANGFUSE_BASE_URL
    public, secret = settings.LANGFUSE_PUBLIC_KEY, settings.LANGFUSE_SECRET_KEY
    try:
        parsed = urlsplit(base)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(char.isspace() for char in base)
            or any(
                not isinstance(value, str)
                or not value
                or len(value) > 4096
                or any(char.isspace() or ord(char) < 32 or char == ":" for char in value)
                for value in (public, secret)
            )
        ):
            raise ValueError
        _ = parsed.port
    except (TypeError, ValueError):
        raise PromptConfigurationError("Langfuse 프롬프트 저장소 설정을 확인하세요.") from None

    try:
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as http:
            yield LangfuseAPI(
                base_url=base.rstrip("/"), username=public, password=secret, httpx_client=http
            )
    except (PromptUnavailable, PromptNotFound):
        raise
    except Exception:
        # SDK 예외에는 URL·서버 응답·키가 포함될 수 있어 외부에 전달하지 않는다.
        raise PromptUnavailable("Langfuse 프롬프트 저장소를 확인하지 못했습니다.") from None


def _record(identifier, name, text, fingerprint, created_at, *, allow_unknown_time=False):
    try:
        valid_id = isinstance(identifier, str) and str(UUID(identifier)) == identifier
        created = (
            None
            if allow_unknown_time and created_at == ""
            else datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        )
        if (
            not valid_id
            or not isinstance(name, str)
            or not name.strip()
            or len(name) > 150
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 12000
            or not isinstance(fingerprint, str)
            or sha256(text.encode("utf-8")).hexdigest() != fingerprint
            or (created is not None and created.utcoffset() is None)
        ):
            raise ValueError
    except (TypeError, ValueError, AttributeError, UnicodeError):
        raise PromptUnavailable("프롬프트 버전의 저장 내용이 올바르지 않습니다.") from None
    return {
        "id": identifier,
        "name": name,
        "text": text,
        "sha256": fingerprint,
        "created_at": created_at,
    }


def _entry(prompt, seen=None):
    if prompt.name != PROMPT_NAME or prompt.type != "text":
        raise PromptUnavailable("프롬프트 버전의 형식이 올바르지 않습니다.")
    if type(prompt.version) is not int or prompt.version < 1:
        raise PromptUnavailable("프롬프트 버전 번호가 올바르지 않습니다.")
    if not isinstance(prompt.prompt, str):
        raise PromptUnavailable("프롬프트 버전의 형식이 올바르지 않습니다.")
    fingerprint = sha256(prompt.prompt.encode("utf-8")).hexdigest()
    config = prompt.config
    if not isinstance(config, dict):
        raise PromptUnavailable("프롬프트 설정 형식이 올바르지 않습니다.")
    metadata = config.get("govbiz")
    if "govbiz" in config and metadata is None:
        raise PromptUnavailable("프롬프트 버전의 식별 정보가 올바르지 않습니다.")
    if metadata is not None:
        if not isinstance(metadata, dict) or set(metadata) != {
            "id",
            "name",
            "sha256",
            "created_at",
        }:
            raise PromptUnavailable("프롬프트 버전의 식별 정보가 올바르지 않습니다.")
        if not isinstance(metadata["sha256"], str) or not re.fullmatch(
            r"[a-f0-9]{64}", metadata["sha256"]
        ):
            raise PromptUnavailable("프롬프트 해시 형식이 올바르지 않습니다.")
        record = _record(
            metadata["id"], metadata["name"], prompt.prompt, fingerprint, metadata["created_at"]
        )
        if metadata["sha256"] == fingerprint and (seen is None or metadata["id"] not in seen):
            return {**record, "version": prompt.version}
    # Langfuse에서 직접 만든 버전에는 버전 번호로 고정 ID를 부여한다.
    return {
        **_record(
            str(uuid5(PROMPT_NAMESPACE, f"{PROMPT_NAME}:{prompt.version}")),
            f"Langfuse 버전 {prompt.version}",
            prompt.prompt,
            fingerprint,
            "",
            allow_unknown_time=True,
        ),
        "version": prompt.version,
    }


def list_versions():
    """전체 버전 확인에 실패하면 일부 목록을 정상 결과로 반환하지 않는다."""
    with prompt_api() as api:
        versions = set()
        for page in range(1, MAX_PAGES + 1):
            result = api.prompts.list(
                name=PROMPT_NAME, page=page, limit=PAGE_SIZE, request_options=REQUEST_OPTIONS
            )
            for item in result.data:
                if item.name == PROMPT_NAME:
                    if item.type != "text" or any(
                        type(v) is not int or v < 1 for v in item.versions
                    ):
                        raise PromptUnavailable("프롬프트 목록이 올바르지 않습니다.")
                    versions.update(item.versions)
            if result.meta.page != page or result.meta.total_pages > MAX_PAGES:
                raise PromptUnavailable("프롬프트 목록을 모두 확인할 수 없습니다.")
            if page >= result.meta.total_pages:
                break
        else:
            raise PromptUnavailable("프롬프트 목록을 모두 확인할 수 없습니다.")

        result = []
        seen = set()
        for version in sorted(versions):
            prompt = api.prompts.get(
                PROMPT_NAME, version=version, resolve=False, request_options=REQUEST_OPTIONS
            )
            if prompt.version != version:
                raise PromptUnavailable("프롬프트 버전이 일치하지 않습니다.")
            entry = _entry(prompt, seen)
            if entry["id"] in seen:
                raise PromptUnavailable("프롬프트 식별자가 중복되었습니다.")
            seen.add(entry["id"])
            result.append(entry)
        return list(reversed(result))


def get_version(identifier):
    for item in list_versions():
        if item["id"] == str(identifier):
            return item
    raise PromptNotFound("선택한 프롬프트 버전이 존재하지 않습니다.")


def create_version(*, id, name, text, sha256, created_at):
    record = _record(str(id), name, text, sha256, created_at)
    metadata = {key: record[key] for key in ("id", "name", "sha256", "created_at")}
    with prompt_api() as api:
        prompt = api.prompts.create(
            request=CreateTextPromptRequest(
                name=PROMPT_NAME, prompt=text, type="text", labels=[], config={"govbiz": metadata}
            ),
            request_options=REQUEST_OPTIONS,
        )
        entry = _entry(prompt)
        if entry is None or {key: entry[key] for key in record} != record:
            raise PromptUnavailable("저장된 프롬프트 버전을 확인하지 못했습니다.")
        return entry
