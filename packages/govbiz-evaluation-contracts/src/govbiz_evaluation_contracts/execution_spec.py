"""접수와 실행이 공유하는 실행 명세. SDK 없이 실제 소스·입력 바이트를 고정한다."""

import argparse
import ast
import json
from hashlib import sha256
from pathlib import Path

from .resources import source_path

AI = "backend/ai-service/"
OPS = "backend/ops-service/apps/evaluations/"
EVIDENCE = "evaluation/support-program-evidence/"
PIPELINES = "pipelines/"
RELEASE_PATH = Path(__file__).with_name("execution_release.json")
EVALUATION_SCOPE = "fixed-answer-context-only"
DEPENDENCIES = (
    "packages/govbiz-ai-runtime/pyproject.toml",
    "packages/govbiz-evaluation-contracts/pyproject.toml",
    "evaluation/pyproject.toml",
    PIPELINES + "pyproject.toml",
    PIPELINES + "uv.lock",
)
EVALUATION_FILES = (
    EVIDENCE + "evaluate.py",
    EVIDENCE + "official_snapshot.py",
    EVIDENCE + "verify_flow.py",
    EVIDENCE + "reporting.py",
    OPS + "managed_materials.py",
    AI + "app/support_program_evidence/models.py",
    AI + "app/support_program_identity.py",
    *DEPENDENCIES,
)
GENERATION_FILES = (
    EVIDENCE + "evaluate.py",
    EVIDENCE + "official_snapshot.py",
    EVIDENCE + "verify_flow.py",
    AI + "app/config.py",
    AI + "app/support_program_evidence/prompt.py",
    AI + "app/support_program_evidence/agent.py",
    AI + "app/support_program_evidence/answer_service.py",
    AI + "app/support_program_evidence/models.py",
    AI + "app/support_program_evidence/errors.py",
    AI + "app/tracing.py",
    AI + "app/support_program_llm.py",
    AI + "app/support_program_identity.py",
    *DEPENDENCIES,
)
PIPELINE_FILES = (
    "packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts/__init__.py",
    "packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts/resources.py",
    "packages/govbiz-ai-runtime/src/govbiz_ai_runtime/__init__.py",
    EVIDENCE + "__init__.py",
    *(EVIDENCE + part + "/__init__.py" for part in ("evaluators", "reports", "integrations", "preparation")),
    AI + "app/support_program_evidence/__init__.py",
    PIPELINES + "__init__.py",
    PIPELINES + "serve.py",
    PIPELINES + "flows/__init__.py",
    PIPELINES + "evaluation/__init__.py",
    PIPELINES + "evaluation/flows.py",
    PIPELINES + "evaluation/capture.py",
    PIPELINES + "evaluation/rag.py",
    PIPELINES + "evaluation/tasks.py",
    PIPELINES + "evaluation/clients.py",
    EVIDENCE + "budget_client.py",
    OPS + "catalog.py",
    OPS + "recovery_inputs.py",
    OPS + "execution_spec.py",
    OPS + "quality_policy.py",
    OPS + "vector_cache.py",
    OPS + "artifact_files.py",
    OPS + "managed_materials.py",
)
RAG_FILES = (
    EVIDENCE + "rag_evaluate.py",
    EVIDENCE + "rag_reporting.py",
    EVIDENCE + "reporting.py",
    OPS + "rag_replay.py",
    AI + "app/support_program_evidence/models.py",
    AI + "app/support_program_identity.py",
    *DEPENDENCIES,
)

RAG_GENERATION_FILES = (
    *GENERATION_FILES,
    OPS + "vector_cache.py",
    *(
        EVIDENCE + name + ".py"
        for name in ("rag_live", "rag_budget", "embedding_budget", "budget_client")
    ),
    *(
        AI + "app/" + name + ".py"
        for name in (
            "support_program_embedding",
            "support_program_evidence/service",
        )
    ),
)


class ExecutionSpecMismatch(ValueError):
    """모델 호출 전 명세 검증 실패. 외부 오류 본문을 담지 않는다."""


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_digest(path):
    return sha256(path.read_bytes()).hexdigest()


def evaluation_version(root=None):
    return digest({name: file_digest(source_path(name, root)) for name in EVALUATION_FILES})


def generation_settings(root=None):
    """실제 바인딩의 리터럴을 읽는다. 알 수 없는 표현으로 바뀌면 재검토가 필요하다."""
    config = ast.parse(source_path(AI + "app/config.py", root).read_text())
    defaults = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in config.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id
        in {"DEFAULT_LLM_MODEL_TIMEOUT_SECONDS", "DEFAULT_LLM_RUN_TIMEOUT_SECONDS"}
    }
    agent = ast.parse(source_path(AI + "app/support_program_evidence/agent.py", root).read_text())
    bindings = [
        node
        for node in ast.walk(agent)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "bind"
    ]
    if len(bindings) != 1:
        raise ValueError("Generation binding needs review")
    bound = {
        item.arg: ast.literal_eval(item.value)
        for item in bindings[0].keywords
        if item.arg in {"max_tokens", "store", "reasoning"}
    }
    timeout = next(item.value for item in bindings[0].keywords if item.arg == "timeout")
    if not isinstance(timeout, ast.Name) or timeout.id != "model_timeout_seconds":
        raise ValueError("Generation timeout binding needs review")
    runner = ast.parse(source_path(EVIDENCE + "evaluate.py", root).read_text())
    clients = [
        node
        for node in ast.walk(runner)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"AsyncOpenAI", "ChatOpenAI"}
    ]
    retries = [
        ast.literal_eval(next(item.value for item in client.keywords if item.arg == "max_retries"))
        for client in clients
    ]
    if len(retries) != 2 or any(value != 0 for value in retries):
        raise ValueError("Generation retry policy needs review")
    input_limit = next(
        ast.literal_eval(node.value)
        for node in runner.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "MAX_INPUT_TOKENS"
    )
    return {
        "max_input_tokens": input_limit,
        "max_output_tokens": bound["max_tokens"],
        "store": bound["store"],
        "reasoning": bound["reasoning"],
        "model_timeout_seconds": defaults["DEFAULT_LLM_MODEL_TIMEOUT_SECONDS"],
        "run_timeout_seconds": defaults["DEFAULT_LLM_RUN_TIMEOUT_SECONDS"],
        "max_retries": retries[0],
        "response_format": "strict_json_schema",
    }


def build_release(root=None):
    """저장소 및 실행기에서 동일하게 생성한다. 생성 시각·산출물 자체는 해시에 넣지 않는다."""

    def fingerprint(paths):
        files = {name: file_digest(source_path(name, root)) for name in paths}
        return {"sha256": digest(files), "files": files}

    prompt = ast.parse(source_path(AI + "app/support_program_evidence/prompt.py", root).read_text())
    assignment = next(node for node in prompt.body if isinstance(node, ast.Assign))
    # 현재 프롬프트 계약은 리터럴 문자열.strip()이다. 임의 Python을 실행하지 않는다.
    value = assignment.value
    if not (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "strip"
        and not value.args
        and not value.keywords
    ):
        raise ValueError("Prompt expression needs review")
    prompt_text = ast.literal_eval(value.func.value).strip()
    prompt_sha256 = sha256(prompt_text.encode()).hexdigest()
    evaluation = fingerprint(EVALUATION_FILES)
    evaluation["version"] = evaluation["sha256"]
    evaluation["scope"] = EVALUATION_SCOPE
    datasets = {}
    catalog = json.loads(source_path(OPS + "capture_catalog.json", root).read_text())
    rag_plans = json.loads(source_path(OPS + "rag_live_plans.json", root).read_text())
    for item in catalog:
        fixture_hash = file_digest(source_path(EVIDENCE + item["fixture"], root))
        if fixture_hash != item["fixture_sha256"]:
            raise ValueError("Catalog fixture differs")
        datasets[item["id"]] = {
            "fixture_sha256": fixture_hash,
            "case_ids": item["case_ids"],
            "captures": {
                capture["id"]: file_digest(source_path(EVIDENCE + capture["path"], root))
                for capture in item["captures"]
            },
        }
        if "evaluation_scope" in item:
            datasets[item["id"]]["evaluation_scope"] = item["evaluation_scope"]
            plan = rag_plans.get(item["id"])
            if item.get("replay_only") and plan is not None:
                raise ValueError("Replay-only Core captures cannot have a direct AI live plan")
            if plan is not None:
                if plan["fixture_sha256"] != fixture_hash or plan["case_ids"] != item["case_ids"]:
                    raise ValueError("RAG call plan input differs")
                datasets[item["id"]]["live_plan"] = plan
            datasets[item["id"]]["capture_kinds"] = {
                capture["id"]: json.loads(
                    (source_path(EVIDENCE + capture["path"], root)).read_bytes()
                )["execution"]["kind"]
                for capture in item["captures"]
            }
    rag_evaluation = fingerprint(RAG_FILES)
    rag_evaluation.update(version=rag_evaluation["sha256"], scope="source-chunks-retrieval-answer")
    return {
        "schema_version": 1,
        "default_prompt": {"text": prompt_text, "sha256": prompt_sha256},
        "quality_policy": {
            "definition": ast.literal_eval(
                next(
                    node.value
                    for node in ast.parse(
                        source_path(OPS + "quality_policy.py", root).read_text()
                    ).body
                    if isinstance(node, ast.Assign) and node.targets[0].id == "POLICY"
                )
            ),
            "code_sha256": file_digest(source_path(OPS + "quality_policy.py", root)),
        },
        "evaluation": evaluation,
        "rag_evaluation": rag_evaluation,
        "generation": {
            **fingerprint(GENERATION_FILES),
            "prompt_sha256": prompt_sha256,
            "settings": generation_settings(root),
        },
        "rag_generation": {
            **fingerprint(RAG_GENERATION_FILES),
            "prompt_sha256": prompt_sha256,
            "settings": generation_settings(root),
            "source_mode": "fixed-source-and-chunks",
            "index_storage": "isolated-in-memory",
            "document_vectors": "content-addressed-evaluation-cache-v1",
        },
        "pipeline": fingerprint(PIPELINE_FILES),
        "datasets": datasets,
    }


def read_release(dataset_id=None):
    release = json.loads(RELEASE_PATH.read_text())
    if dataset_id is not None:
        from .catalog import get_snapshot
        from .managed_materials import release_dataset

        snapshot = get_snapshot(dataset_id)
        if snapshot is not None:
            release["datasets"][dataset_id] = release_dataset(snapshot)
    return release


def profile(release, dataset_id, mode, config):
    rag = (
        release["datasets"][dataset_id].get("evaluation_scope") == "source-chunks-retrieval-answer"
    )
    if rag:
        from .rag_replay import POLICY

        if mode not in {"replay", "recovery", "live"} or (mode != "live" and config):
            raise ValueError("Invalid RAG execution mode")
        if mode == "live" and not config:
            raise ValueError("RAG generation requires an approved call plan")
    evaluation = release["rag_evaluation"] if rag else release["evaluation"]
    generation = release["rag_generation" if rag else "generation"] if mode == "live" else None
    if mode == "live" and "prompt" in config:
        from .catalog import validate_prompt_snapshot

        if rag:
            raise ValueError("Custom prompt versions require fixed-context evaluation")
        validate_prompt_snapshot(config["prompt"])
        generation = {**generation, "prompt": config["prompt"], "prompt_sha256": config["prompt"]["sha256"]}
    if rag and mode == "live":
        from .vector_cache import operations

        rag_operations = operations(
            release["datasets"][dataset_id]["live_plan"], config["document_vectors"]
        )
    return {
        "schema_version": 2,
        "evaluation_scope": evaluation["scope"],
        "quality_policy": {
            "definition": POLICY,
            "code_sha256": evaluation["files"][OPS + "rag_replay.py"],
        }
        if rag
        else release["quality_policy"],
        "dataset_id": dataset_id,
        "dataset": release["datasets"][dataset_id],
        "execution_mode": mode,
        "evaluation": evaluation,
        "pipeline": release["pipeline"],
        "generation": generation,
        "live_config": config if mode == "live" else {},
        "model_operations": [
            {
                **item,
                "model": config["model"] if item["kind"] == "answer" else config["embedding_model"],
            }
            for item in rag_operations
        ]
        if rag and mode == "live"
        else [
            {
                "id": f"answer:{case_id}",
                "kind": "answer",
                "case_id": case_id,
                "model": config["model"],
                "max_output_tokens": config["max_output_tokens"],
                **(
                    {"max_input_tokens": config["max_input_tokens"]}
                    if "max_input_tokens" in config
                    else {}
                ),
            }
            for case_id in release["datasets"][dataset_id]["case_ids"]
        ]
        if mode == "live"
        else [],
    }


def make_spec(
    release,
    dataset_id,
    mode,
    config,
    candidate_id,
    reference_id,
    reference_config=None,
    baseline_version=None,
    baseline_review_id=None,
    recovery_config=None,
):
    pinned = profile(release, dataset_id, mode, config)
    captures = pinned["dataset"]["captures"]
    recovery = recovery_config or {}
    reference = reference_config or {}
    return {
        **pinned,
        "profile_sha256": digest(pinned),
        "candidate_capture_id": candidate_id,
        "reference_capture_id": reference_id,
        "candidate_sha256": recovery.get("capture_sha256")
        or (None if mode == "live" else captures[candidate_id]),
        "reference_sha256": recovery.get("reference_capture_sha256")
        or reference.get("capture_sha256")
        or captures[reference_id],
        "reference_config": reference,
        "baseline_version": baseline_version,
        "baseline_review_id": baseline_review_id,
        "recovery_config": recovery,
    }


def verify_spec(spec, spec_hash, actual_release, **selection):
    try:
        if not spec or digest(spec) != spec_hash:
            raise ExecutionSpecMismatch("Execution specification is missing or corrupt")
        snapshot = spec.get("dataset", {}).get("managed_snapshot")
        if snapshot is not None:
            from .managed_materials import release_dataset, validate_snapshot

            snapshot = validate_snapshot(snapshot)
            identifier = snapshot["catalog"]["id"]
            if identifier != selection["dataset_id"] or identifier in actual_release["datasets"]:
                raise ExecutionSpecMismatch("Managed material identity differs")
            actual_release = {
                **actual_release,
                "datasets": {**actual_release["datasets"], identifier: release_dataset(snapshot)},
            }
        actual = make_spec(
            actual_release,
            baseline_version=spec["baseline_version"],
            baseline_review_id=spec["baseline_review_id"],
            **selection,
        )
        if spec != actual:
            raise ExecutionSpecMismatch("Execution environment differs from accepted specification")
    except (KeyError, TypeError) as exc:
        raise ExecutionSpecMismatch("Invalid execution specification") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    release = build_release(args.root)
    if args.write:
        source_path(OPS + "execution_release.json", args.root).write_text(
            json.dumps(release, ensure_ascii=False, indent=2) + "\n"
        )
    elif release != json.loads(source_path(OPS + "execution_release.json", args.root).read_text()):
        raise SystemExit("Execution release is stale; run execution_spec.py --write and review it")
    print("Execution release verified")


if __name__ == "__main__":
    main()
