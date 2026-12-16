"""Ops API와 평가 실행기가 공유하는 저장 캡처 허용 목록."""

import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from .model_operations import DEEPEVAL_VERSION, MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS, model_operations

DATASETS = {
    item["id"]: item
    for item in json.loads(Path(__file__).with_name("capture_catalog.json").read_text())
}
LEGACY_DATASET_ID = "target-coverage-20260907-v1"
LIVE_CAPTURE_ID = "new-model-response"
RAG_SCOPE = "source-chunks-retrieval-answer"
DEFAULT_ALLOWED_MODELS = "gpt-6-luna,gpt-6-sol,gpt-5.6-luna"
_managed_snapshot = ContextVar("managed_evaluation_snapshot", default=None)
_snapshot_reader = ContextVar("managed_evaluation_snapshot_reader", default=None)


@contextmanager
def evaluation_context(*, snapshot_reader):
    """The caller supplies storage access; contracts never import a service or its settings."""
    token = _snapshot_reader.set(snapshot_reader)
    try:
        yield
    finally:
        _snapshot_reader.reset(token)



@contextmanager
def managed_snapshot_context(snapshot):
    """실행기는 DB 없이 해당 실행에 고정한 자료만 조회한다. 전역 목록을 변경하지 않는다."""
    from .managed_materials import validate_snapshot

    snapshot = validate_snapshot(snapshot)
    token = _managed_snapshot.set(snapshot)
    try:
        yield
    finally:
        _managed_snapshot.reset(token)


def get_snapshot(dataset_id):
    if dataset_id in DATASETS:
        return None
    from .managed_materials import MANAGED_ID, validate_snapshot

    if not isinstance(dataset_id, str) or not MANAGED_ID.fullmatch(dataset_id):
        raise KeyError(dataset_id)
    snapshot = _managed_snapshot.get()
    if snapshot is not None:
        if snapshot["catalog"]["id"] != dataset_id:
            raise KeyError(dataset_id)
        return snapshot
    reader = _snapshot_reader.get()
    if reader is None:
        raise KeyError(dataset_id)
    snapshot = validate_snapshot(reader(dataset_id))
    if snapshot["catalog"]["id"] != dataset_id:
        raise KeyError(dataset_id)
    return snapshot


def get_dataset(dataset_id):
    return DATASETS[dataset_id] if dataset_id in DATASETS else get_snapshot(dataset_id)["catalog"]


def dataset_label(dataset_id):
    try:
        return get_dataset(dataset_id)["label"]
    except KeyError:
        return dataset_id


def read_managed_evidence(name):
    from .managed_materials import encoded

    match = re.fullmatch(
        r"managed/(managed-[a-f0-9]{32}-v[1-9][0-9]{0,8})/(fixture|capture)\.json", name
    )
    if match is None:
        raise ValueError("Invalid managed evidence")
    return encoded(get_snapshot(match[1])[match[2]])


def allowed_models():
    """API와 실행기가 함께 허용한 모델만 선택한다. 기본 모델은 항상 보존한다."""
    configured = os.environ.get("LLMOPS_LIVE_MODEL", "gpt-6-luna").strip()
    models = [
        configured,
        *(
            item.strip()
            for item in os.environ.get("LLMOPS_ALLOWED_MODELS", DEFAULT_ALLOWED_MODELS).split(",")
        ),
    ]
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}", model) for model in models):
        raise ValueError("평가 허용 모델 설정을 확인하세요.")
    return list(dict.fromkeys(models))


def evaluation_scope(dataset_id):
    return get_dataset(dataset_id).get("evaluation_scope", "fixed-answer-context-only")


def live_config(
    dataset_id, *, model=None, faithfulness_enabled=False,
    answer_relevancy_enabled=False,
):
    models = allowed_models()
    model = models[0] if model is None else model
    if model not in models:
        raise ValueError("서버에서 허용한 평가 모델을 선택하세요.")
    dataset = get_dataset(dataset_id)
    if evaluation_scope(dataset_id) == RAG_SCOPE:
        raise ValueError("Retired evaluation scope")
    if type(faithfulness_enabled) is not bool:
        raise ValueError("근거 충실도 평가 설정을 확인하세요.")
    if type(answer_relevancy_enabled) is not bool:
        raise ValueError("질문 관련성 평가 설정을 확인하세요.")
    if answer_relevancy_enabled and not faithfulness_enabled:
        raise ValueError("질문 관련성 평가는 근거 충실도 평가와 함께 사용합니다.")
    config = {
        "model": model,
        "fixture_sha256": dataset["fixture_sha256"],
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "max_input_tokens": MAX_INPUT_TOKENS,
        **({"faithfulness_enabled": True, "faithfulness_version": DEEPEVAL_VERSION} if faithfulness_enabled else {}),
        **({"answer_relevancy_enabled": True, "answer_relevancy_version": DEEPEVAL_VERSION} if answer_relevancy_enabled else {}),
    }
    config["max_model_calls"] = len(model_operations(dataset["case_ids"], config))
    return config


def experiment_config(config, case_ids, experiment):
    if (not isinstance(experiment, dict) or set(experiment) != {"judge_model", "before_id"}
            or experiment.get("judge_model") not in allowed_models()
            or config.get("faithfulness_enabled") is not True
            or config.get("answer_relevancy_enabled") is not True):
        raise ValueError("비교 평가의 판정 모델과 지표를 확인하세요.")
    before_id = experiment["before_id"]
    if before_id is not None and (not isinstance(before_id, str) or str(UUID(before_id)) != before_id):
        raise ValueError("비교 대상 실행 ID를 확인하세요.")
    result = {**config, "experiment": experiment}
    result["max_model_calls"] = len(model_operations(case_ids, result))
    return result


def validate_execution(
    dataset_id, candidate_id, reference_id, execution_mode, config
):
    selected = selection(dataset_id, candidate_id, reference_id)
    if execution_mode == "live":
        prompt = config.get("prompt") if isinstance(config, dict) else None
        if isinstance(config, dict) and "prompt" in config:
            validate_prompt_snapshot(prompt)
            if evaluation_scope(dataset_id) == RAG_SCOPE:
                raise ValueError("프롬프트 버전은 고정 근거 평가에서만 선택할 수 있습니다.")
        base_config = {key: value for key, value in config.items() if key != "prompt"} if isinstance(config, dict) else config
        if not isinstance(config, dict) or config.get("model") not in allowed_models():
            raise ValueError("허용된 모델을 선택하세요.")
        expected = live_config(
            dataset_id, model=config["model"],
            faithfulness_enabled=config.get("faithfulness_enabled", False),
            answer_relevancy_enabled=config.get("answer_relevancy_enabled", False),
        )
        if "experiment" in config:
            expected = experiment_config(expected, selected[0]["case_ids"], config["experiment"])
        if (
            candidate_id != LIVE_CAPTURE_ID
            or base_config != expected
            or type(config.get("max_model_calls")) is not int
            or type(config.get("max_output_tokens")) is not int
            or type(config.get("max_input_tokens")) is not int
        ):
            raise ValueError("전송 자료·모델·호출 예산이 변경되었습니다. 새로고침 후 확인하세요.")
    elif execution_mode != "replay" or candidate_id == LIVE_CAPTURE_ID or config:
        raise ValueError("평가 실행 방식과 후보 자료가 일치하지 않습니다.")
    return selected


def validate_prompt_snapshot(prompt):
    """Validate the exact immutable bytes pinned to a fixed-context run."""
    required = {"id", "name", "text", "sha256"}
    if not isinstance(prompt, dict) or not required <= set(prompt) <= required | {"version"}:
        raise ValueError("프롬프트 버전을 확인하세요.")
    try:
        valid_id = isinstance(prompt["id"], str) and str(UUID(prompt["id"])) == prompt["id"]
    except (ValueError, AttributeError):
        valid_id = False
    name, body, fingerprint = prompt["name"], prompt["text"], prompt["sha256"]
    if (
        not valid_id
        or ("version" in prompt and (type(prompt["version"]) is not int or prompt["version"] < 1))
        or not isinstance(name, str) or not name.strip() or len(name) > 150
        or not isinstance(body, str) or not body.strip() or len(body) > 12000
        or not isinstance(fingerprint, str)
        or sha256(body.encode("utf-8")).hexdigest() != fingerprint
    ):
        raise ValueError("프롬프트 버전의 내용 또는 해시가 일치하지 않습니다.")


def selection(dataset_id, candidate_capture_id, reference_capture_id):
    try:
        dataset = get_dataset(dataset_id)
        captures = {item["id"]: item for item in dataset["captures"]}
        candidate = (
            {"id": LIVE_CAPTURE_ID, "label": "새 모델 응답"}
            if candidate_capture_id == LIVE_CAPTURE_ID
            else captures[candidate_capture_id]
        )
        reference = (
            {
                "id": reference_capture_id,
                "label": f"검토 기준 · {reference_run_id(reference_capture_id)[:8]}",
            }
            if reference_capture_id.startswith("run:")
            else captures[reference_capture_id]
        )
        return dataset, candidate, reference
    except KeyError:
        raise ValueError("평가 자료에 등록된 기준·후보 실행을 선택하세요.") from None


def reference_run_id(capture_id):
    value = capture_id.removeprefix("run:")
    if not capture_id.startswith("run:") or str(UUID(value)) != value:
        raise ValueError("올바른 기준 실행 ID가 필요합니다.")
    return value


def validate_reference_config(dataset_id, capture_id, config):
    if not capture_id.startswith("run:"):
        if config:
            raise ValueError("저장 기준에는 실행 명세를 지정할 수 없습니다.")
        return
    keys = {"run_id", "capture_sha256", "fixture_sha256"}
    rag = evaluation_scope(dataset_id) == RAG_SCOPE
    if rag:
        keys |= {"assessment_id", "assessment_input_sha256"}
    if (
        not isinstance(config, dict)
        or set(config) != keys
        or config["run_id"] != reference_run_id(capture_id)
        or config["fixture_sha256"] != get_dataset(dataset_id)["fixture_sha256"]
        or not isinstance(config["capture_sha256"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", config["capture_sha256"])
    ):
        raise ValueError("기준 실행의 자료·응답 명세가 일치하지 않습니다.")
    if rag and (
        type(config["assessment_id"]) is not int
        or config["assessment_id"] < 1
        or not isinstance(config["assessment_input_sha256"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", config["assessment_input_sha256"])
    ):
        raise ValueError("RAG 기준의 합격 판정 근거가 필요합니다.")


def public_datasets(*, managed_items=(), include_builtins=True):
    from .execution_spec import digest, profile, read_release

    result = []
    for item in [*(DATASETS.values() if include_builtins else ()), *managed_items]:
        release = read_release(item["id"])
        # New paid evaluations always include the approved faithfulness judge.
        # Keep the internal default unchanged so pinned historical executions remain readable.
        config = live_config(item["id"], faithfulness_enabled=True, answer_relevancy_enabled=True)
        options = [{**config, "model": model} for model in allowed_models()] if config else []
        result.append(
            {
                "id": item["id"],
                "label": item["label"],
                "evaluation_scope": evaluation_scope(item["id"]),
                "case_ids": item["case_ids"],
                "fixture": item["fixture"],
                "live_config": config,
                "live_options": [
                    {
                        "live_config": option,
                        "execution_profile": digest(profile(release, item["id"], "live", option)),
                    }
                    for option in options
                ],
                "faithfulness_options": [
                    {
                        "live_config": option,
                        "execution_profile": digest(profile(release, item["id"], "live", option)),
                    }
                    for option in (
                        live_config(item["id"], model=model, faithfulness_enabled=True, answer_relevancy_enabled=True)
                        for model in allowed_models()
                    )
                ],
                "execution_profiles": {
                    mode: (
                        digest(
                            profile(
                                release,
                                item["id"],
                                mode,
                                config if mode == "live" else {},
                            )
                        )
                        if mode != "live" or config
                        else None
                    )
                    for mode in ("replay", "live")
                },
                "captures": [
                    {"id": capture["id"], "label": capture["label"]} for capture in item["captures"]
                ],
            }
        )
    return result
