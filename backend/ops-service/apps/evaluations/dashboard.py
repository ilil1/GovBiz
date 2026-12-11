"""저장된 실측 결과를 같은 평가 조건끼리 묶는 읽기 전용 대시보드."""

import math
import re

from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .catalog import allowed_models, dataset_label
from .execution_spec import digest
from .models import EvaluationDatasetRevision, EvaluationRun

RUN_LIMIT = 200
FIXED_SCOPE = "fixed-answer-context-only"
METRICS = (
    "status",
    "citation",
    "faithfulness",
    "relevancy",
    "retrieval",
    "latency",
    "input_tokens",
    "output_tokens",
)
MAX_RECOVERY_DEPTH = 32


def number(value, *, rate=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return value if not rate or value <= 1 else None


def fingerprint(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def generation_config_fingerprint(origin):
    """모델 이름 외 생성 조건을 비교한다. 과거에 없는 명세를 현재 설정으로 채우지 않는다."""
    config = origin.live_config
    if not isinstance(origin.execution_spec, dict) or not isinstance(config, dict):
        return None
    generation = origin.execution_spec.get("generation")
    if (
        not isinstance(generation, dict)
        or not fingerprint(generation.get("sha256"))
        or not isinstance(generation.get("settings"), dict)
        or not generation["settings"]
        or any(
            type(config.get(key)) is not int or config[key] < 1
            for key in ("max_input_tokens", "max_output_tokens")
        )
    ):
        return None
    return digest(
        {
            "generation": {"sha256": generation["sha256"], "settings": generation["settings"]},
            "live_config": {
                key: config.get(key)
                for key in (
                    "max_input_tokens",
                    "max_output_tokens",
                    "embedding_model",
                    "embedding_dimensions",
                    "source_mode",
                )
            },
        }
    )


def recovery_origin(run, sources):
    """복구 체인의 실제 live 실행을 찾고 재평가에서 파생된 체인을 구별한다."""
    current = run
    visited = set()
    for _ in range(MAX_RECOVERY_DEPTH + 1):
        if current is None or current.id is None or current.id in visited:
            return None, False
        visited.add(current.id)
        if current.execution_mode == "live":
            return current, False
        if current.execution_mode == "replay":
            return None, True
        if current.execution_mode not in {"recovery", "judge"} or not isinstance(
            current.recovery_config, dict
        ):
            return None, False
        if current.execution_mode == "judge":
            config = current.recovery_config
            provenance = {
                "source_run_id": config.get("source_run_id"),
                "source_spec_sha256": config.get("source_spec_sha256"),
                "source_capture_sha256": config.get("capture_sha256"),
                "approval_sha256": config.get("approval_sha256"),
            }
            if (
                config.get("kind") != "saved-answer-judgement"
                or config.get("source_run_id") != str(current.source_run_id)
                or (
                    current.status == "COMPLETED"
                    and current.comparison.get("judge_resume") != provenance
                )
            ):
                return None, False
        if (
            current.execution_mode == "recovery"
            and current.status == "COMPLETED"
            and current.recovery_config.get("judge_resume") is not None
            and current.comparison.get("judge_resume") != current.recovery_config["judge_resume"]
        ):
            return None, False
        if current.recovery_config.get("reassessment_kind") == "stored-response-reassessment":
            return None, True
        if sources is None:
            # 직접 연결된 객체를 사용하는 순수 집계에서도 숨은 DB 조회를 하지 않는다.
            current = current._state.fields_cache.get("source_run")
        else:
            current = sources.get(current.source_run_id)
    return None, False


def measurement(run, origin):
    """replay는 새 실측으로 세지 않는다. 복구는 원본 live 실행 시각에 귀속한다."""
    if (
        origin is None
        or origin.execution_mode != "live"
        or origin.id is None
        or not isinstance(origin.live_config, dict)
        or not isinstance(run.execution_spec, dict)
    ):
        return None
    comparison = run.comparison
    scope = comparison.get("scope")
    fixture = comparison.get("fixture_sha256")
    case_ids = comparison.get("case_ids")
    evaluator = run.execution_spec.get("evaluation", {}).get("version")
    if (
        not fingerprint(fixture)
        or not fingerprint(evaluator)
        or not isinstance(case_ids, list)
        or not case_ids
        or any(not isinstance(case, str) for case in case_ids)
        or len(set(case_ids)) != len(case_ids)
    ):
        return None
    values = dict.fromkeys(METRICS)
    samples = dict.fromkeys(METRICS)
    # 같은 평균이라도 측정 사례가 다르면 전회 대비 차이를 표시하지 않는다.
    coverage = dict.fromkeys(METRICS)
    retrieval_k = None
    if scope == FIXED_SCOPE and comparison.get("schema_version") == 2:
        execution = comparison.get("candidate_execution", {})
        model = execution.get("model")
        capture = execution.get("capture_sha256")
        prompt = execution.get("prompt_sha256")
        metrics = {row["key"]: row.get("candidate") for row in comparison.get("metrics", [])}
        cases = comparison.get("cases", [])
        for key, source, field in (
            ("status", "statusAccuracy", "status_match"),
            ("citation", "referenceCitationRecall", "citation_recall"),
        ):
            values[key] = number(metrics.get(source), rate=True)
            measured = sorted(
                row["case_id"]
                for row in cases
                if number(row.get("candidate", {}).get(field), rate=True) is not None
            )
            samples[key] = len(measured)
            coverage[key] = digest(measured)
        # AI 판정은 채점 조건이 확인되고 사례별 값과 평균이 일치할 때만 노출한다.
        # 측정 사례와 채점기 설정이 모두 같을 때만 전회 대비를 허용한다.
        for metric, metric_source, score_field, judge_field in (
            (
                "faithfulness",
                "semanticFaithfulness",
                "semantic_faithfulness",
                "faithfulness_judge_sha256",
            ),
            (
                "relevancy",
                "semanticAnswerRelevancy",
                "semantic_answer_relevancy",
                "answer_relevancy_judge_sha256",
            ),
        ):
            judge = execution.get(judge_field)
            average = number(metrics.get(metric_source), rate=True)
            if not fingerprint(judge) or average is None:
                continue
            scores = []
            for row in cases:
                if not isinstance(row, dict) or not isinstance(row.get("candidate"), dict):
                    scores = []
                    break
                value = row["candidate"].get(score_field)
                if value is None:
                    continue
                score = number(value, rate=True)
                if score is None or row.get("case_id") not in case_ids:
                    scores = []
                    break
                scores.append((row["case_id"], score))
            measured = sorted(case for case, _ in scores)
            if (
                scores
                and len(measured) == len(set(measured))
                and math.isclose(
                    sum(value for _, value in scores) / len(scores),
                    average,
                    rel_tol=1e-9,
                    abs_tol=1e-9,
                )
            ):
                values[metric] = average
                samples[metric] = len(measured)
                coverage[metric] = digest({"case_ids": measured, "judge": judge})
        for key, source in (
            ("latency", "meanLatencyMs"),
            ("input_tokens", "meanInputTokens"),
            ("output_tokens", "meanOutputTokens"),
        ):
            values[key] = number(metrics.get(source))
        # 저장 요약은 지연·토큰 평균의 표본 수를 보존하지 않아 추이 차이는 계산하지 않는다.
    else:
        return None
    if not model or model != origin.live_config.get("model") or not fingerprint(capture):
        return None
    group = {
        "dataset_id": run.dataset_id,
        "dataset_label": dataset_label(run.dataset_id),
        "model": model,
        "scope": scope,
        "fixture_sha256": fixture,
        "evaluator_version": evaluator,
        "case_ids": sorted(case_ids),
        "retrieval_k": retrieval_k,
    }
    return (
        group,
        origin.id,
        {
            "run_id": str(run.id),
            "source_run_id": str(origin.id) if origin != run else None,
            "mode": run.execution_mode,
            "measured_at": (origin.started_at or origin.created_at).isoformat(),
            "evaluated_at": (run.finished_at or run.created_at).isoformat(),
            "prompt_sha256": prompt if fingerprint(prompt) else None,
            "generation_config_sha256": generation_config_fingerprint(origin),
            "values": values,
            "samples": samples,
            "coverage": coverage,
        },
    )


def dashboard_data(runs, total, sources=None):
    groups = {}
    seen = set()
    excluded = {"replay": 0, "incomplete": 0, "unverifiable": 0, "duplicate": 0}
    states = {"completed": 0, "failed": 0, "active": 0, "cancelled": 0}
    for run in runs:
        state = (
            "completed"
            if run.status == "COMPLETED"
            else "cancelled"
            if run.status == "CANCELLED"
            else "failed"
            if run.status in {"FAILED", "CRASHED", "RESULT_ERROR"}
            else "active"
        )
        states[state] += 1
        origin, is_reassessment = recovery_origin(run, sources)
        if run.execution_mode == "replay" or is_reassessment:
            excluded["replay"] += 1
            continue
        if run.status != "COMPLETED":
            excluded["incomplete"] += 1
            continue
        item = measurement(run, origin)
        if item is None:
            excluded["unverifiable"] += 1
            continue
        group, origin_id, point = item
        key = digest(group)
        # 같은 원본 실행의 복구 결과만 중복 처리한다. 독립 실행의 답변이 같아도 각각 센다.
        if (key, origin_id) in seen:
            excluded["duplicate"] += 1
            continue
        seen.add((key, origin_id))
        groups.setdefault(key, {**group, "id": key, "points": []})["points"].append(point)
    for group in groups.values():
        group["points"].sort(key=lambda point: (point["measured_at"], point["run_id"]))
    series = sorted(
        groups.values(), key=lambda group: group["points"][-1]["measured_at"], reverse=True
    )
    models = allowed_models()
    return {
        "as_of": timezone.now().isoformat(),
        "configured_model": models[0],
        "allowed_models": models,
        "window": {
            "limit": RUN_LIMIT,
            "loaded": len(runs),
            "total": total,
            "truncated": total > len(runs),
        },
        "states": states,
        "excluded": excluded,
        "series": series,
    }


@never_cache
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_dashboard(request):
    # 산출물 서버·Prefect·OpenAI 호출이나 상태 동기화 없이 DB의 검증된 요약만 읽는다.
    # 기본 자료와의 과거 실행은 그대로 보존하되, 관리자가 게시한 자료의 이력만 집계한다.
    revisions = EvaluationDatasetRevision.objects.values("id")
    runs = (
        EvaluationRun.objects.filter(dataset_id__in=revisions)
        .select_related("source_run")
        .order_by("-created_at", "-id")
    )
    total = runs.count()
    selected = list(runs[:RUN_LIMIT])
    sources = {run.id: run for run in selected}
    # 직계 원본은 JOIN 결과를 재사용하고, 더 깊은 조상은 깊이별로 한 번에 읽는다.
    for run in selected:
        source = run._state.fields_cache.get("source_run")
        if source is not None:
            sources[source.id] = source
    attempted = set()
    for _ in range(MAX_RECOVERY_DEPTH):
        missing = {
            run.source_run_id
            for run in sources.values()
            if run.execution_mode in {"recovery", "judge"}
            and run.source_run_id is not None
            and run.source_run_id not in sources
            and run.source_run_id not in attempted
        }
        if not missing:
            break
        attempted.update(missing)
        found = EvaluationRun.objects.in_bulk(missing)
        if not found:
            break
        sources.update(found)
    return Response(dashboard_data(selected, total, sources))
