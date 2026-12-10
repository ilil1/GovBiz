"""Ops storage adapters for the shared immutable evaluation catalog."""

from contextlib import contextmanager

from govbiz_evaluation_contracts import catalog as _catalog
from govbiz_evaluation_contracts.managed_materials import validate_snapshot

DATASETS = _catalog.DATASETS
LEGACY_DATASET_ID = _catalog.LEGACY_DATASET_ID
LIVE_CAPTURE_ID = _catalog.LIVE_CAPTURE_ID
MAX_INPUT_TOKENS = _catalog.MAX_INPUT_TOKENS
RAG_SCOPE = _catalog.RAG_SCOPE
DEFAULT_ALLOWED_MODELS = _catalog.DEFAULT_ALLOWED_MODELS
managed_snapshot_context = _catalog.managed_snapshot_context
allowed_models = _catalog.allowed_models
reference_run_id = _catalog.reference_run_id


def _database_snapshot(dataset_id):
    from .models import EvaluationDatasetRevision

    revision = EvaluationDatasetRevision.objects.filter(pk=dataset_id).first()
    if revision is None:
        raise KeyError(dataset_id)
    return validate_snapshot(revision.snapshot)


@contextmanager
def contract_context():
    from .vector_cache import discover

    with _catalog.evaluation_context(snapshot_reader=_database_snapshot, vector_reader=discover):
        yield


def get_snapshot(dataset_id):
    with contract_context():
        return _catalog.get_snapshot(dataset_id)


def get_dataset(dataset_id):
    with contract_context():
        return _catalog.get_dataset(dataset_id)


def dataset_label(dataset_id):
    with contract_context():
        return _catalog.dataset_label(dataset_id)


def managed_datasets():
    """Expose only the latest published revisions of nonarchived datasets."""
    from .models import EvaluationDatasetRevision

    result, seen = [], set()
    for revision in EvaluationDatasetRevision.objects.filter(dataset__archived=False).order_by(
        "dataset_id", "-number"
    ):
        if revision.dataset_id not in seen:
            seen.add(revision.dataset_id)
            snapshot = validate_snapshot(revision.snapshot)
            if snapshot["fixture"]["scope"] != RAG_SCOPE:
                result.append(snapshot["catalog"])
    return result


def read_managed_evidence(name):
    with contract_context():
        return _catalog.read_managed_evidence(name)


def evaluation_scope(dataset_id):
    with contract_context():
        return _catalog.evaluation_scope(dataset_id)


def live_config(
    dataset_id,
    *,
    model=None,
    document_vectors=None,
    faithfulness_enabled=False,
    answer_relevancy_enabled=False,
):
    with contract_context():
        return _catalog.live_config(
            dataset_id,
            model=model,
            document_vectors=document_vectors,
            faithfulness_enabled=faithfulness_enabled,
            answer_relevancy_enabled=answer_relevancy_enabled,
        )


def validate_execution(
    dataset_id,
    candidate_id,
    reference_id,
    execution_mode,
    config,
    *,
    pinned_vectors=False,
    verified_prompt=None,
):
    with contract_context():
        if isinstance(config, dict) and "prompt" in config:
            prompt = config["prompt"]
            _catalog.validate_prompt_snapshot(prompt)
            resolved = (
                verified_prompt if verified_prompt is not None else prompt_snapshot(prompt["id"])
            )
            if resolved != prompt:
                raise ValueError("선택한 프롬프트 버전이 변경되었거나 존재하지 않습니다.")
        return _catalog.validate_execution(
            dataset_id,
            candidate_id,
            reference_id,
            execution_mode,
            config,
            pinned_vectors=pinned_vectors,
        )


def prompt_snapshot(prompt_id):
    from .langfuse_prompts import PromptNotFound, PromptUnavailable, get_version
    from .models import EvaluationPrompt

    legacy = EvaluationPrompt.objects.filter(pk=prompt_id).first()
    try:
        prompt = get_version(str(prompt_id))
        if legacy is not None and not legacy_prompt_matches(prompt, legacy):
            raise PromptUnavailable("기존 프롬프트와 Langfuse 버전이 일치하지 않습니다.")
        return {key: prompt[key] for key in ("id", "name", "text", "sha256", "version")}
    except PromptNotFound:
        # Before explicit import, old database versions remain available as legacy records.
        pass
    if legacy is None:
        raise ValueError("선택한 프롬프트 버전이 존재하지 않습니다.")
    return {"id": str(legacy.pk), "name": legacy.name, "text": legacy.text, "sha256": legacy.sha256}


def legacy_prompt_matches(prompt, legacy):
    from django.utils.dateparse import parse_datetime

    created_at = prompt.get("created_at")
    try:
        created = parse_datetime(created_at) if isinstance(created_at, str) else None
        return (
            all(prompt[key] == getattr(legacy, key) for key in ("name", "text", "sha256"))
            and created is not None
            and created.utcoffset() is not None
            and created == legacy.created_at
        )
    except (KeyError, ValueError, TypeError):
        return False


def selection(dataset_id, candidate_capture_id, reference_capture_id):
    with contract_context():
        return _catalog.selection(dataset_id, candidate_capture_id, reference_capture_id)


def validate_reference_config(dataset_id, capture_id, config):
    with contract_context():
        return _catalog.validate_reference_config(dataset_id, capture_id, config)


def public_datasets(*, include_managed=False, include_builtins=True):
    with contract_context():
        return _catalog.public_datasets(
            managed_items=managed_datasets() if include_managed else (),
            include_builtins=include_builtins,
        )
