"""공고 답변 지시문의 직접 적용, 평가 승인 후 적용과 이전 버전 복원을 관리한다."""

import re
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from uuid import UUID, uuid5

from django.conf import settings
from django.db import connection
from django.utils import timezone
from django.views.decorators.cache import never_cache
from govbiz_evaluation_contracts.catalog import validate_prompt_snapshot
from langfuse.api.commons.errors.not_found_error import NotFoundError
from langfuse.api.prompts import CreateTextPromptRequest
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .artifact_store import ResultsUnavailable
from .langfuse_prompts import PROMPT_NAMESPACE, REQUEST_OPTIONS, PromptUnavailable, prompt_api
from .models import EvaluationRun
from .prompt_views import default_prompt, valid_prompt_content
from .reviews import review_material, review_state

DEFAULT_NAME = "서비스 기본 프롬프트"


class ReleaseConflict(Exception):
    pass


def _serving_name():
    environment = settings.LANGFUSE_ENVIRONMENT
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", environment):
        raise PromptUnavailable
    return f"govbiz-evidence-serving-{environment}"


@contextmanager
def _release_lock(*, wait_seconds=0):
    # MySQL 연결 잠금으로 Ops 복제본 간 변경을 직렬화한다. 원격 호출 중 DB 트랜잭션은 열지 않는다.
    name = "govbiz-evidence-release-" + settings.LANGFUSE_ENVIRONMENT
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [name, wait_seconds])
        if cursor.fetchone()[0] != 1:
            raise ReleaseConflict
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def _default():
    return {
        "version": 0,
        "source": "default",
        "name": DEFAULT_NAME,
        **default_prompt(),
        "evaluation_version": None,
        "run_id": None,
        "review_id": None,
        "previous_version": None,
        "restored_version": None,
        "actor": None,
        "reason": None,
        "created_at": None,
    }


def _entry(item, name):
    meta = item.config["govbiz_release"]
    previous = meta["previous_version"]
    restored = meta["restored_version"]
    direct = meta.get("source") == "direct"
    if meta["run_id"] is None:
        if meta["review_id"] is not None or meta["evaluation_version"] is not None:
            raise PromptUnavailable
        if direct:
            if restored == 0 or not valid_prompt_content(
                {"name": meta["name"], "text": item.prompt}
            ):
                raise PromptUnavailable
        elif restored is None and not (
            item.version == 1
            and previous == 0
            and meta.get("source") == "initial_default"
            and meta["name"] == DEFAULT_NAME
        ):
            raise PromptUnavailable
    elif (
        direct
        or str(UUID(meta["run_id"])) != meta["run_id"]
        or type(meta["review_id"]) is not int
        or meta["review_id"] < 1
        or type(meta["evaluation_version"]) is not int
        or meta["evaluation_version"] < 1
    ):
        raise PromptUnavailable
    if (
        item.name != name
        or item.type != "text"
        or item.version < 1
        or type(previous) is not int
        or not 0 <= previous < item.version
        or (restored is not None and (type(restored) is not int or not 0 <= restored < previous))
        or not all(
            isinstance(meta[k], str) and meta[k].strip() for k in ("name", "actor", "reason")
        )
        or len(meta["reason"]) > 300
        or datetime.fromisoformat(meta["created_at"]).tzinfo is None
        or not item.prompt.strip()
        or len(item.prompt) > 12000
        or sha256(item.prompt.encode()).hexdigest() != meta["sha256"]
    ):
        raise PromptUnavailable
    fields = (
        "name",
        "sha256",
        "evaluation_version",
        "run_id",
        "review_id",
        "previous_version",
        "restored_version",
        "actor",
        "reason",
        "created_at",
    )
    return {
        **{key: meta[key] for key in fields},
        "version": item.version,
        "text": item.prompt,
        "source": "direct" if direct else "evaluation" if meta["run_id"] else "default",
    }


def _load(name, version=None):
    if version == 0:
        return _default()
    with prompt_api() as api:
        selector = {"label": "production"} if version is None else {"version": version}
        try:
            item = api.prompts.get(name, **selector, resolve=False, request_options=REQUEST_OPTIONS)
        except NotFoundError:
            # 라벨 손실과 최초 사용을 구분한다. 저장소 장애를 기본 버전으로 숨기지 않는다.
            if version is not None:
                raise PromptUnavailable from None
            page = api.prompts.list(name=name, limit=100, request_options=REQUEST_OPTIONS)
            if page.data or page.meta.total_items:
                raise PromptUnavailable from None
            return _default()
        if (version is None and "production" not in item.labels) or (
            version is not None and item.version != version
        ):
            raise PromptUnavailable
        return _entry(item, name)


def _serving_prompt_id(name, version):
    # 등록 전 기본값(v0)에는 운영 프롬프트 ID가 없다.
    return str(uuid5(PROMPT_NAMESPACE, f"{name}:{version}")) if version else None


def _source_prompt_id(release):
    """기존 운영 이력도 적용 당시 평가 명세에서 원본 ID를 확인한다."""
    if release["run_id"] is None:
        return None
    prompt = (
        EvaluationRun.objects.filter(pk=release["run_id"], execution_mode="live")
        .values_list("execution_spec__generation__prompt", flat=True)
        .first()
    )
    try:
        validate_prompt_snapshot(prompt)
    except ValueError:
        return None
    if (
        prompt.get("version") != release["evaluation_version"]
        or prompt["sha256"] != release["sha256"]
    ):
        return None
    return prompt["id"]


def scheduled_prompt():
    """AI 서비스가 사용하는 운영 버전을 회차별 실행 명세에 고정한다."""
    if not settings.LLMOPS_PROMPT_RELEASES_ENABLED:
        return None
    try:
        name = _serving_name()
        release = _load(name)
        if release["version"] == 0:
            # 운영 이력이 한 번도 없으면 AI 서비스도 기본 지시문을 사용한다.
            return None
        prompt = {
            "id": _serving_prompt_id(name, release["version"]),
            "name": release["name"],
            "version": release["version"],
            "text": release["text"],
            "sha256": release["sha256"],
        }
        validate_prompt_snapshot(prompt)
        return prompt
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise PromptUnavailable from exc


def _prior_release(name, current, version):
    # 운영 프롬프트에 수동으로 작성한 초안이 있어도 복원 대상에 포함하지 않는다.
    if version >= current["version"]:
        raise ReleaseConflict
    if version == 0:
        return _default()
    while current["previous_version"] >= version:
        current = _load(name, current["previous_version"])
        if current["version"] == version:
            return current
    raise ReleaseConflict


def _approved(run_id, review_id):
    # 정기 평가의 운영 버전을 수동 평가용 버전으로 다시 배포하지 않는다.
    run = EvaluationRun.objects.filter(
        pk=run_id,
        status="COMPLETED",
        execution_mode="live",
        evaluationscheduleoccurrence__isnull=True,
    ).first()
    if not run:
        raise ReleaseConflict
    prompt = run.live_config.get("prompt")
    generation = run.execution_spec.get("generation") or {}
    try:
        validate_prompt_snapshot(prompt)
    except ValueError:
        raise ReleaseConflict from None
    if (
        "version" not in prompt
        or generation.get("prompt") != prompt
        or generation.get("prompt_sha256") != prompt["sha256"]
    ):
        raise ReleaseConflict
    material = review_material(run)
    state = review_state(run, material)
    if not state["can_promote"] or state["reviews"][0]["id"] != review_id:
        raise ReleaseConflict
    return {
        "name": prompt["name"],
        "sha256": prompt["sha256"],
        "text": prompt["text"],
        "evaluation_version": prompt["version"],
        "run_id": str(run.pk),
        "review_id": review_id,
    }


def _publish(name, target, *, previous, restore, actor, reason):
    metadata = {
        **{
            key: target[key]
            for key in ("name", "evaluation_version", "run_id", "review_id", "sha256")
        },
        "previous_version": previous,
        "restored_version": restore,
        "actor": actor,
        "reason": reason.strip(),
        "created_at": timezone.now().isoformat(),
    }
    if target.get("source") == "direct":
        # 직접 작성한 버전을 복원해도 원본의 출처는 유지한다.
        metadata["source"] = "direct"
    elif previous == 0 and target["run_id"] is None and restore is None:
        metadata["source"] = "initial_default"
    # 운영 기록을 수정하거나 지우지 않는다. 롤백도 기존 본문을 담은 새 버전이다.
    with prompt_api() as api:
        item = api.prompts.create(
            request=CreateTextPromptRequest(
                name=name,
                type="text",
                prompt=target["text"],
                labels=["production"],
                config={"govbiz_release": metadata},
            ),
            request_options=REQUEST_OPTIONS,
        )
        if item.config != {"govbiz_release": metadata} or "production" not in item.labels:
            raise PromptUnavailable
        return _entry(item, name)


def register_default_prompt(*, environment, expected_sha256, actor):
    """운영 이력이 비어 있을 때만 현재 서비스 기본 지시문을 그대로 등록한다."""
    if (
        not settings.LLMOPS_PROMPT_RELEASES_ENABLED
        or environment != settings.LANGFUSE_ENVIRONMENT
        or not expected_sha256
        or not actor.strip()
    ):
        raise ReleaseConflict
    entry, _ = _register_initial(actor.strip(), expected_sha256=expected_sha256)
    return entry


def ensure_default_prompt():
    """초기화 시 운영 이력이 있으면 기존 버전을 유지한다."""
    if not settings.LLMOPS_PROMPT_RELEASES_ENABLED:
        return None, False
    return _register_initial("ops-bootstrap")


def _register_initial(actor, *, expected_sha256=None):
    name = _serving_name()
    # 동시 초기화는 먼저 시작한 작업이 끝난 뒤 같은 잠금 안에서 운영 버전을 다시 읽는다.
    automatic = expected_sha256 is None
    with _release_lock(wait_seconds=30 if automatic else 0):
        current = _load(name)
        if current["version"] != 0:
            if automatic:
                return current, False
            raise ReleaseConflict
        if not automatic and current["sha256"] != expected_sha256:
            raise ReleaseConflict
        entry = _publish(
            name,
            current,
            previous=0,
            restore=None,
            actor=actor,
            reason="서비스 기본 프롬프트를 변경 없이 최초 운영 버전으로 등록",
        )
        return entry, True


def _change(name, data, actor):
    with _release_lock():
        current = _load(name)
        if current["version"] != data["expected_version"]:
            raise ReleaseConflict
        restore = data.get("restore_version")
        if "direct_prompt" in data:
            draft = data["direct_prompt"]
            target = {
                "source": "direct",
                "name": draft["name"].strip(),
                "text": draft["text"],
                "sha256": sha256(draft["text"].encode()).hexdigest(),
                "run_id": None,
                "review_id": None,
                "evaluation_version": None,
            }
        elif restore is None:
            target = _approved(data["run_id"], data["review_id"])
        else:
            target = _prior_release(name, current, restore)
        if target["sha256"] == current["sha256"] or (
            "direct_prompt" not in data and target["sha256"] != data["target_sha256"]
        ):
            raise ReleaseConflict
        return _publish(
            name,
            target,
            previous=current["version"],
            restore=restore,
            actor=actor,
            reason=data["reason"],
        )


def _valid(data):
    common = {"environment", "expected_version", "reason"}
    if (
        not isinstance(data, dict)
        or type(data.get("expected_version")) is not int
        or data["expected_version"] < 0
        or not isinstance(data.get("reason"), str)
        or not 0 < len(data["reason"].strip()) <= 300
    ):
        return False
    if set(data) == common | {"direct_prompt"}:
        return valid_prompt_content(data["direct_prompt"])
    if not isinstance(data.get("target_sha256"), str) or not re.fullmatch(
        r"[0-9a-f]{64}", data["target_sha256"]
    ):
        return False
    if set(data) == common | {"restore_version", "target_sha256"}:
        return type(data["restore_version"]) is int and data["restore_version"] >= 0
    return (
        set(data) == common | {"run_id", "review_id", "target_sha256"}
        and isinstance(data["run_id"], str)
        and re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", data["run_id"])
        and type(data["review_id"]) is int
        and data["review_id"] > 0
    )


@never_cache
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def production_prompt(request):
    if not settings.LLMOPS_PROMPT_RELEASES_ENABLED:
        return Response({"code": "PROMPT_RELEASES_DISABLED"}, status=409)
    environment = settings.LANGFUSE_ENVIRONMENT
    try:
        name = _serving_name()
        if request.method == "POST":
            if not _valid(request.data):
                return Response({"code": "INVALID_PROMPT_RELEASE"}, status=400)
            if request.data["environment"] != environment:
                raise ReleaseConflict
            entry = _change(name, request.data, request.user.get_username())
        else:
            version = request.query_params.get("version")
            if version is not None and not re.fullmatch(r"0|[1-9][0-9]{0,8}", version):
                return Response({"code": "INVALID_PROMPT_RELEASE"}, status=400)
            entry = _load(name, int(version) if version is not None else None)
        return Response(
            {
                "environment": environment,
                "release": {
                    **entry,
                    "prompt_id": _serving_prompt_id(name, entry["version"]),
                    "source_prompt_id": _source_prompt_id(entry),
                    "previous_prompt_id": _serving_prompt_id(name, entry["previous_version"]),
                    "restored_prompt_id": _serving_prompt_id(name, entry["restored_version"]),
                },
            }
        )
    except (ReleaseConflict, ResultsUnavailable):
        return Response({"code": "PROMPT_RELEASE_CONFLICT"}, status=409)
    except (PromptUnavailable, OSError, KeyError, ValueError, TypeError):
        return Response({"code": "PROMPT_STORE_UNAVAILABLE"}, status=503)
