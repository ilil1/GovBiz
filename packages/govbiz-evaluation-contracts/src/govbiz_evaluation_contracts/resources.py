"""Resolve execution identifiers against the current checkout or installed packages."""

from importlib.util import find_spec
import os
from pathlib import Path, PurePosixPath

AI = "backend/ai-service/app/"
OPS = "backend/ops-service/apps/evaluations/"
EVIDENCE = "evaluation/support-program-evidence/"
PROJECT = "llm-evaluation-pipelines/"
ENGINE = PROJECT + "engine/"
HISTORY = "evaluation/answer-history/"
CONTRACTS = "packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts/"
RUNTIME = "packages/govbiz-ai-runtime/src/govbiz_ai_runtime/"

# Execution specifications and the metadata bundle share these stable keys.
METADATA = {
    "packages/govbiz-ai-runtime/pyproject.toml": "packages/govbiz-ai-runtime/pyproject.toml",
    "packages/govbiz-evaluation-contracts/pyproject.toml": "packages/govbiz-evaluation-contracts/pyproject.toml",
    "evaluation/pyproject.toml": ENGINE + "pyproject.toml",
    "pipelines/pyproject.toml": PROJECT + "pyproject.toml",
    "pipelines/uv.lock": PROJECT + "uv.lock",
}
BUNDLED_NAMES = {path: key for key, path in METADATA.items()}

# A key identifies one implementation. Never search for another copy on disk.
ENGINE_MODULES = {
    "evaluators": ("evaluate", "rag_evaluate"),
    "reports": ("reporting",),
    "integrations": (
        "budget_client", "artifact_client", "journal", "embedding_budget",
        "rag_budget", "faithfulness", "answer_relevancy",
    ),
    "preparation": ("verify_flow", "official_snapshot", "revise_official_reference", "core_flow_rag"),
}
SOURCES = {
    **METADATA,
    "pipelines/__init__.py": PROJECT + "__init__.py",
    "pipelines/serve.py": PROJECT + "serve.py",
    **{
        "pipelines/evaluation/" + name: PROJECT + "orchestration/" + name
        for name in ("__init__.py", "flows.py", "capture.py", "tasks.py", "clients.py", "memory_results.py")
    },
    EVIDENCE + "__init__.py": ENGINE + "__init__.py",
    **{EVIDENCE + part + "/__init__.py": ENGINE + part + "/__init__.py" for part in ENGINE_MODULES},
    **{
        EVIDENCE + name + ".py": ENGINE + part + "/" + name + ".py"
        for part, modules in ENGINE_MODULES.items() for name in modules
    },
    **{
        OPS + name: CONTRACTS + name
        for name in (
            "catalog.py", "execution_spec.py", "managed_materials.py", "quality_policy.py",
            "artifact_files.py", "recovery_inputs.py", "vector_cache.py",
            "capture_catalog.json", "execution_release.json",
        )
    },
}


def evidence_root(root=None):
    """Only offline replays and Ops history readers need the archive."""
    if root is not None:
        return Path(root) / HISTORY
    return Path(os.environ.get("LLMOPS_EVIDENCE_DIR", HISTORY))


def _package(name):
    spec = find_spec(name)
    if spec is None or spec.origin is None:
        raise ModuleNotFoundError(f"Required evaluation package is not installed: {name}")
    return Path(spec.origin).resolve().parent


def _current_path(name):
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in str(path):
        raise ValueError("Invalid evidence resource identifier")
    name = str(path)
    if name.startswith(AI):
        return RUNTIME + name.removeprefix(AI)
    if name.startswith(EVIDENCE) and name.endswith(".json"):
        return HISTORY + name.removeprefix(EVIDENCE)
    if name in SOURCES:
        return SOURCES[name]
    if name in SOURCES.values() or name.startswith((CONTRACTS, RUNTIME, HISTORY)):
        return name
    raise ValueError(f"Unknown evaluation resource: {name}")


def source_path(name, root=None):
    """Resolve the same resource for source verification and installed execution."""
    current = _current_path(name)
    if root is not None:
        root = Path(root).resolve()
        candidate = root / current
        if not candidate.resolve().is_relative_to(root):
            raise ValueError("Evidence resource escapes repository")
        if current.startswith((PROJECT, HISTORY)) and not candidate.is_file():
            raise FileNotFoundError(candidate)
        return candidate

    if current in BUNDLED_NAMES:
        return Path(__file__).parent / "_inputs" / BUNDLED_NAMES[current]
    if current.startswith(HISTORY):
        return evidence_root() / current.removeprefix(HISTORY)
    if current.startswith(CONTRACTS):
        return Path(__file__).parent / current.removeprefix(CONTRACTS)
    if current.startswith(RUNTIME):
        return _package("govbiz_ai_runtime") / current.removeprefix(RUNTIME)
    if current.startswith(ENGINE):
        return _package("support_program_evidence") / current.removeprefix(ENGINE)
    return _package("pipelines") / current.removeprefix(PROJECT)
