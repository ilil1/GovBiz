"""실제 공고에 대한 두 프롬프트의 실행 접수와 문항별 자동 비교."""

import json
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from govbiz_evaluation_contracts.catalog import experiment_config, validate_prompt_snapshot
from govbiz_evaluation_contracts.execution_spec import digest, profile
from govbiz_evaluation_contracts.managed_materials import encoded
from govbiz_evaluation_contracts.model_operations import paired_verdict
from govbiz_evaluation_contracts.question_materials import (
    KINDS,
    draft_error,
    experiment_capacity,
    material_error,
    preparation_spec,
)

from .admission import AdmissionUnavailable, lock_admission, require_open
from .artifact_store import ResultsUnavailable, read_db_artifact
from .budget import BudgetUnavailable, close_run_reservation, reserve
from .catalog import LIVE_CAPTURE_ID, allowed_models, live_config, prompt_snapshot
from .dataset_management import DatasetConflict, change_dataset
from .execution_spec import read_release
from .experiment_materials import batch_content, verified_sources
from .models import EvaluationArtifact, EvaluationRun, PromptExperiment
from .schedule_settings import live_enabled
from .services import RequestConflict, cancel_run, dispatch_run, submit_run


def plan_experiment(user, data):
    sources = verified_sources(user, data["sources"])
    models = allowed_models()
    if data["model"] not in models or data["judge_model"] not in models:
        raise ValueError("허용된 모델을 선택하세요.")
    prompts = [
        prompt_snapshot(identifier) if identifier else None
        for identifier in (data["before"], data["after"])
    ]
    for prompt in prompts:
        if prompt:
            validate_prompt_snapshot(prompt)
    release = read_release()
    labels = [
        {key: prompt[key] for key in ("id", "name", "sha256", "version") if key in prompt}
        if prompt
        else {"name": "기본 프롬프트", "sha256": release["generation"]["prompt_sha256"]}
        for prompt in prompts
    ]
    if labels[0]["sha256"] == labels[1]["sha256"]:
        raise ValueError("본문이 다른 프롬프트 두 개를 선택하세요.")
    count = len(sources)
    plan = {
        "sources": [{k: src[k] for k in ("source", "title", "url", "sha256")} for src in sources],
        "release": digest(release),
        "prompts": labels,
        "model": data["model"],
        "judge_model": data["judge_model"],
        "repeats": data["repeats"],
        "cases": count * len(KINDS),
        "datasets": (count + 2) // 3,
        "preparation_calls": 2 * count,
        "usage": experiment_capacity(count, data["repeats"], data["model"], data["judge_model"]),
    }
    return plan, sources, prompts


def start_experiment(user, data):
    if data.get("confirm_paid_run") is not True:
        raise ValueError("유료 실행 동의가 필요합니다.")
    request_id = data["request_id"]
    stamp = digest(
        {
            key: str(value) if key in ("request_id", "before", "after") else value
            for key, value in data.items()
        }
    )

    def replay(item):
        if item.requested_by_id != user.pk or item.request_hash != stamp:
            raise RequestConflict
        return item

    existing = PromptExperiment.objects.filter(pk=request_id).first()
    if existing:
        return replay(existing)
    # 원문 증명·프롬프트 조회는 DB 잠금 밖에서 끝낸다.
    plan, sources, prompts = plan_experiment(user, data)
    if digest(plan) != data["plan_hash"]:
        raise RequestConflict
    release = read_release()
    if digest(release) != plan["release"]:
        raise RequestConflict
    spec = preparation_spec(
        len(sources),
        plan["repeats"],
        plan["model"],
        plan["judge_model"],
        digest(sources),
        digest(release["pipeline"]),
    )
    preparation_id = uuid4()
    plan.update(pairs=[], preparation_id=str(preparation_id), _prompts=prompts)
    with transaction.atomic():
        item, created = PromptExperiment.objects.get_or_create(
            id=request_id, defaults={"requested_by": user, "request_hash": stamp, "plan": plan}
        )
        if not created:
            return replay(item)
        require_open(lock_admission())
        if not live_enabled():
            raise ValueError("새 모델 평가를 활성화해야 문항을 생성할 수 있습니다.")
        run = EvaluationRun.objects.create(
            pk=preparation_id,
            experiment=item,
            requested_by=user,
            dataset_id=f"experiment-{item.pk}",
            candidate_capture_id="prepare",
            reference_capture_id="prepare",
            execution_mode="prepare",
            live_config=spec["live_config"],
            execution_spec=spec,
            execution_spec_sha256=digest(spec),
            model_api_calls=None,
        )
        reserve(run)
        raw = encoded(sources)
        EvaluationArtifact.objects.create(
            run_id=run.pk,
            name="request.json",
            content=raw,
            sha256=sha256(raw).hexdigest(),
            byte_size=len(raw),
        )
    return item


def _checked_sources(run, plan):
    sources = json.loads(read_db_artifact(run.pk, "request.json"))
    results = json.loads(read_db_artifact(run.pk, "capture/capture.json"))["documents"]
    if (
        digest(sources) != run.execution_spec["sources_sha256"]
        or len(sources) != len(plan["sources"])
        or not isinstance(results, list)
        or len(results) != len(sources)
    ):
        raise ResultsUnavailable
    accepted, reviews, required = [], [], []
    seen = set()
    for index, (source, result) in enumerate(zip(sources, results, strict=True)):
        required.append((index * 2, f"material:{index}:generate"))
        if isinstance(result, dict) and draft_error(source, result.get("draft")) is None:
            required.append((index * 2 + 1, f"material:{index}:verify"))
        error = material_error(source, result)
        questions = result["draft"]["questions"] if not error else []
        keys = {"".join(q["question"].split()).casefold() for q in questions}
        if keys & seen:
            error, questions = "DUPLICATE", []
        if not error:
            seen.update(keys)
            accepted.append({**source, "questions": questions})
        reviews.append(
            {"title": source["title"], "url": source["url"], "error": error, "questions": questions}
        )
    calls = run.budget_reservation.calls.order_by("sequence")
    if (
        calls.filter(settled_at=None).exists()
        or list(calls.values_list("sequence", "operation_id")) != required
    ):
        raise ResultsUnavailable
    plan["materials"] = reviews
    return accepted


def _publish(item, sources, prompts):
    user = item.requested_by
    plan = item.plan
    materials = [batch_content(sources[i : i + 3], i // 3 + 1) for i in range(0, len(sources), 3)]
    pairs = []
    for content in materials:
        draft = change_dataset(
            user=user, request_id=uuid4(), expected_version=0, action="CREATE", content=content
        )
        saved = change_dataset(
            user=user,
            request_id=uuid4(),
            expected_version=draft["version"],
            action="PUBLISH",
            dataset_id=draft["id"],
            automatic="ai",
        )
        dataset = saved["revisions"][0]["id"]
        release = read_release(dataset)
        base = live_config(
            dataset,
            model=plan["model"],
            faithfulness_enabled=True,
            answer_relevancy_enabled=True,
        )
        for repeat in range(1, plan["repeats"] + 1):
            ids = []
            for prompt in prompts:
                config = experiment_config(
                    base,
                    release["datasets"][dataset]["case_ids"],
                    {"judge_model": plan["judge_model"], "before_id": ids[0] if ids else None},
                )
                if prompt:
                    config["prompt"] = prompt
                run, _ = submit_run(
                    user,
                    uuid4(),
                    dataset,
                    LIVE_CAPTURE_ID,
                    "manual",
                    "live",
                    config,
                    confirm_paid_run=True,
                    experiment=item,
                    experiment_prompt=prompt,
                    execution_profile=digest(profile(release, dataset, "live", config)),
                )
                ids.append(str(run.pk))
            pairs.append({"dataset": dataset, "repeat": repeat, "before": ids[0], "after": ids[1]})
    plan.update(
        pairs=pairs,
        material_hash=digest(materials),
        cases=len(sources) * len(KINDS),
        datasets=len(materials),
        questions=[
            {case["id"]: case["question"] for case in group["cases"]} for group in materials
        ],
    )


def finish_preparation(run):
    """상태 갱신과 함께 한 번만 생성 비용을 정산하고 통과한 문항의 비교 예산을 예약한다."""
    item = PromptExperiment.objects.select_for_update().get(pk=run.experiment_id)
    plan = item.plan
    if plan.get("preparation_id") != str(run.pk) or "_prompts" not in plan:
        return
    prompts = plan.pop("_prompts")
    admission = lock_admission()
    close_run_reservation(run)
    plan.update(cases=0, datasets=0)
    if run.status != "COMPLETED" or run.cancel_requested_at:
        plan["preparation_error"] = "GENERATION_FAILED"
    else:
        try:
            sources = _checked_sources(run, plan)
        except (ResultsUnavailable, ValueError, TypeError, KeyError):
            plan["preparation_error"] = "INVALID_RESULT"
        else:
            if not sources:
                plan["preparation_error"] = "NO_VALID_DOCUMENT"
            elif digest(read_release()) != plan["release"]:
                plan["preparation_error"] = "RELEASE_CHANGED"
            else:
                try:
                    with transaction.atomic():
                        require_open(admission)
                        _publish(item, sources, prompts)
                except (
                    AdmissionUnavailable,
                    BudgetUnavailable,
                    DatasetConflict,
                    RequestConflict,
                    ResultsUnavailable,
                    ValueError,
                ):
                    plan["preparation_error"] = "PUBLICATION_FAILED"
    item.save(update_fields=["plan"])


def dispatch_experiments(batch_size):
    """접수·예약된 실행만 전송한다. 중단 후에도 같은 요청 ID로 Prefect가 중복을 제거한다."""
    now = timezone.now()
    pending = EvaluationRun.objects.filter(
        experiment__isnull=False,
        status="REQUESTED",
        prefect_flow_run_id=None,
        cancel_requested_at=None,
    ).filter(Q(sync_attempted_at=None) | Q(sync_attempted_at__lt=now - timedelta(minutes=2)))
    sent = 0
    for run in pending.select_related("requested_by").order_by("created_at")[: max(30, batch_size)]:
        before = run.live_config.get("experiment", {}).get("before_id")
        if before:
            previous = EvaluationRun.objects.get(pk=before, experiment_id=run.experiment_id)
            if previous.status in {"FAILED", "CRASHED", "CANCELLED", "RESULT_ERROR"}:
                try:
                    cancel_run(run, run.requested_by)
                except RequestConflict:
                    pass
                continue
            if previous.status != "COMPLETED":
                continue
        # 잠금을 유지한 채 Prefect를 호출하지 않는다. 동시 실행기는 한 쪽만 진행한다.
        if pending.filter(pk=run.pk, sync_attempted_at=run.sync_attempted_at).update(
            sync_attempted_at=now
        ):
            dispatch_run(run)
            sent += 1
            if sent >= batch_size:
                break


def validate_pair(run, comparison, capture):
    """최종 저장 시에만 양방향 원판정과 공개할 결과를 대조한다."""
    config = run.live_config["experiment"]
    judge = config["judge_model"]
    if (
        capture["judgeModel"] != judge
        or capture["faithfulnessJudge"]["model"] != judge
        or capture["answerRelevancyJudge"]["model"] != judge
    ):
        raise ResultsUnavailable
    before = config["before_id"]
    if not before:
        return
    previous = EvaluationRun.objects.filter(
        pk=before,
        experiment_id=run.experiment_id,
        dataset_id=run.dataset_id,
        status="COMPLETED",
    ).first()
    if (
        not previous
        or previous.comparison["candidate_execution"]["capture_sha256"]
        != capture["beforeCaptureSha256"]
    ):
        raise ResultsUnavailable
    fixture = run.execution_spec["dataset"]["managed_snapshot"]["fixture"]
    for case, saved, row in zip(
        fixture["cases"], capture["cases"], comparison["cases"], strict=True
    ):
        expected = paired_verdict(saved["pairVotes"], case)
        if (
            case["id"] != saved["caseId"]
            or case["id"] != row["case_id"]
            or saved["pairVerdict"] != expected
            or row["candidate"]["pair_verdict"] != expected
        ):
            raise ResultsUnavailable


def experiment_data(experiment):
    plan = {key: value for key, value in experiment.plan.items() if not key.startswith("_")}
    if not plan["pairs"] and plan.get("preparation_id"):
        prep = experiment.runs.get(pk=plan["preparation_id"])
        plan["preparation_calls_used"] = prep.budget_reservation.calls.count()
        if prep.status in {"CANCELLED", "FAILED", "CRASHED"}:
            plan.setdefault("preparation_error", "GENERATION_FAILED")
        return {
            "id": str(experiment.pk),
            "created_at": experiment.created_at,
            "state": "FAILED" if plan.get("preparation_error") else "RUNNING",
            "complete": 0,
            "plan": plan,
            "pairs": [],
            "metrics": [],
            "wins": None,
            "cases": [],
        }
    runs = {
        str(run.pk): run
        for run in experiment.runs.only("id", "status", "error_code", "comparison", "experiment_id")
    }
    pairs = []
    rows = []
    measures = {
        key: []
        for key in (
            "status_match",
            "citation_recall",
            "semantic_faithfulness",
            "semantic_answer_relevancy",
            "facts",
            "violations",
        )
    }
    totals = {key: 0 for key in measures}
    wins = dict(before=0, after=0, tie=0, uncertain=0)
    complete = 0
    failed = False
    for index, pair in enumerate(experiment.plan["pairs"]):
        questions = experiment.plan["questions"][index // experiment.plan["repeats"]]
        a, b = runs[pair["before"]], runs[pair["after"]]
        pairs.append(
            {**pair, "statuses": [a.status, b.status], "errors": [a.error_code, b.error_code]}
        )
        if any(run.status in {"FAILED", "CRASHED", "CANCELLED", "RESULT_ERROR"} for run in (a, b)):
            failed = True
        if a.status != "COMPLETED" or b.status != "COMPLETED":
            continue
        complete += 1
        for left, right in zip(a.comparison["cases"], b.comparison["cases"], strict=True):
            if left["case_id"] != right["case_id"]:
                raise ResultsUnavailable
            x, y = left["candidate"], right["candidate"]
            result = y["pair_verdict"]
            wins[result["winner"]] += 1
            rows.append(
                {
                    "pair": index,
                    "case_id": left["case_id"],
                    "question": questions[left["case_id"]],
                    "winner": result["winner"],
                    "before_status": x["status_match"],
                    "after_status": y["status_match"],
                }
            )
            for key, values in measures.items():
                if key in ("facts", "violations"):
                    observations = zip(result["before"][key], result["after"][key], strict=True)
                else:
                    observations = [(x[key], y[key])]
                for old, new in observations:
                    totals[key] += 1
                    if old is not None and new is not None:
                        values.append((old, new))
    # 한 쪽의 실패나 누락 때문에 전체 실험의 성과가 부풀려지지 않도록 한다.
    state = "FAILED" if failed else "COMPLETED" if complete == len(pairs) else "RUNNING"
    metrics = []
    if state == "COMPLETED":
        for key, points in measures.items():
            before, after = (
                sum(v[i] for v in points) / len(points) if points else None for i in (0, 1)
            )
            metrics.append(
                {
                    "key": key,
                    "before": before,
                    "after": after,
                    "delta": after - before if points else None,
                    "measured": len(points),
                    "total": totals[key],
                }
            )
    return {
        "id": str(experiment.pk),
        "created_at": experiment.created_at,
        "state": state,
        "complete": complete,
        "plan": plan,
        "pairs": pairs,
        "metrics": metrics,
        "wins": wins if metrics else None,
        "cases": rows if metrics else [],
    }
