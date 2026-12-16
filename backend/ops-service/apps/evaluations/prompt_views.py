"""평가용 프롬프트를 등록하고 릴리스의 기본 지시문과 버전을 조회한다."""

from hashlib import sha256
from unicodedata import category
from uuid import uuid4

from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .catalog import legacy_prompt_matches
from .execution_spec import read_release
from .langfuse_prompts import PromptUnavailable, create_version, list_versions
from .models import EvaluationPrompt


def prompt_data(prompt):
    return {
        "id": str(prompt.pk),
        "name": prompt.name,
        "text": prompt.text,
        "sha256": prompt.sha256,
        "created_at": prompt.created_at.isoformat(),
        "source": "legacy",
    }


def _valid_text(value, limit):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= limit
        and all(not category(char).startswith("C") or char in "\n\r\t" for char in value)
    )


def valid_prompt_content(data):
    return (
        isinstance(data, dict)
        and set(data) == {"name", "text"}
        and _valid_text(data["name"], 150)
        and _valid_text(data["text"], 12000)
    )


def default_prompt():
    """평가와 운영 기본값 복원에 같은 릴리스의 본문을 사용한다."""
    release = read_release()
    prompt = release["default_prompt"]
    if not isinstance(prompt, dict) or set(prompt) != {"text", "sha256"}:
        raise ValueError
    text, fingerprint = prompt["text"], prompt["sha256"]
    if (
        not isinstance(text, str)
        or not text.strip()
        or not isinstance(fingerprint, str)
        or sha256(text.encode("utf-8")).hexdigest() != fingerprint
        or release["generation"]["prompt_sha256"] != fingerprint
    ):
        raise ValueError
    return prompt


@never_cache
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_default_prompt(request):
    try:
        prompt = default_prompt()
    except (KeyError, TypeError, ValueError, OSError):
        return Response(
            {"code": "DEFAULT_PROMPT_UNAVAILABLE", "detail": "기본 프롬프트를 확인할 수 없습니다."},
            status=503,
        )
    return Response(prompt)


@never_cache
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def api_prompts(request):
    if request.method == "GET":
        try:
            versions = list_versions()
        except PromptUnavailable:
            return Response(
                {
                    "code": "PROMPT_STORE_UNAVAILABLE",
                    "detail": "프롬프트 저장소를 확인할 수 없습니다.",
                },
                status=503,
            )
        remote_by_id = {item["id"]: item for item in versions}
        legacy = []
        for item in EvaluationPrompt.objects.all():
            existing = remote_by_id.get(str(item.pk))
            if existing is None:
                legacy.append(prompt_data(item))
            elif not legacy_prompt_matches(existing, item):
                return Response(
                    {
                        "code": "PROMPT_STORE_UNAVAILABLE",
                        "detail": "기존 프롬프트와 Langfuse 버전이 일치하지 않습니다.",
                    },
                    status=503,
                )
        return Response({"prompts": [{**item, "source": "langfuse"} for item in versions] + legacy})

    data = request.data
    if not valid_prompt_content(data):
        return Response(
            {"code": "PROMPT_VALIDATION_ERROR", "detail": "이름과 프롬프트 내용을 확인하세요."},
            status=400,
        )
    try:
        prompt = create_version(
            id=str(uuid4()),
            name=data["name"].strip(),
            text=data["text"],
            sha256=sha256(data["text"].encode("utf-8")).hexdigest(),
            created_at=timezone.now().isoformat(),
        )
    except PromptUnavailable:
        return Response(
            {
                "code": "PROMPT_STORE_UNAVAILABLE",
                "detail": "등록 결과를 확인할 수 없습니다. 목록을 확인하세요.",
            },
            status=503,
        )
    return Response({**prompt, "source": "langfuse"}, status=201)
