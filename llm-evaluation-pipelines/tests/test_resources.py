"""Current source paths, installed resources and archived answer integrity."""

import hashlib
import json
from pathlib import Path
import runpy

import pytest

from govbiz_evaluation_contracts.execution_spec import read_release
from govbiz_evaluation_contracts.resources import HISTORY, evidence_root, source_path


ROOT = Path(__file__).resolve().parents[2]


def test_execution_identifiers_match_source_and_installed_bytes():
    release = read_release()
    for group in ("evaluation", "generation", "pipeline"):
        for identifier, expected in release[group]["files"].items():
            source = source_path(identifier, ROOT)
            installed = source_path(identifier)
            assert source.read_bytes() == installed.read_bytes(), identifier
            assert hashlib.sha256(installed.read_bytes()).hexdigest() == expected, identifier


@pytest.mark.parametrize("identifier, current", [
    ("pipelines/serve.py", "llm-evaluation-pipelines/serve.py"),
    ("pipelines/uv.lock", "llm-evaluation-pipelines/uv.lock"),
    ("pipelines/pyproject.toml", "llm-evaluation-pipelines/pyproject.toml"),
    ("pipelines/evaluation/flows.py", "llm-evaluation-pipelines/orchestration/flows.py"),
    ("evaluation/pyproject.toml", "llm-evaluation-pipelines/engine/pyproject.toml"),
    ("evaluation/support-program-evidence/evaluate.py", "llm-evaluation-pipelines/engine/evaluators/evaluate.py"),
    ("evaluation/support-program-evidence/deepeval_judge.py", "llm-evaluation-pipelines/engine/evaluators/deepeval_judge.py"),
    ("evaluation/support-program-evidence/question_generation.py", "llm-evaluation-pipelines/engine/prompt_comparison/question_generation.py"),
    ("evaluation/support-program-evidence/pair_judge.py", "llm-evaluation-pipelines/engine/prompt_comparison/pair_judge.py"),
    ("evaluation/support-program-evidence/openai_client.py", "llm-evaluation-pipelines/engine/integrations/openai_client.py"),
    ("evaluation/support-program-evidence/faithfulness.py", "llm-evaluation-pipelines/engine/evaluators/faithfulness.py"),
    ("evaluation/support-program-evidence/answer_relevancy.py", "llm-evaluation-pipelines/engine/evaluators/answer_relevancy.py"),
    ("evaluation/support-program-evidence/runs/example/capture.json", "evaluation/answer-history/runs/example/capture.json"),
])
def test_identifier_only_resolves_to_its_current_file(tmp_path, identifier, current):
    stale = tmp_path / identifier
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    with pytest.raises(FileNotFoundError):
        source_path(identifier, tmp_path)

    target = tmp_path / current
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("current")
    assert source_path(identifier, tmp_path) == source_path(current, tmp_path) == target
    assert source_path(identifier) == source_path(current)
    target.unlink()
    with pytest.raises(FileNotFoundError):
        source_path(identifier, tmp_path)


@pytest.mark.parametrize("name", [
    "pipelines/_compat/evaluation/flows.py",
    "evaluation/support-program-evidence/_compat/evaluate.py",
    "pipelines/evaluation/unknown.py",
    "evaluation/support-program-evidence/../evaluate.py",
    "/evaluation/answer-history/fixture.json",
    r"evaluation\answer-history\fixture.json",
])
def test_unknown_or_invalid_resource_is_rejected(name, tmp_path):
    for root in (tmp_path, None):
        with pytest.raises(ValueError):
            source_path(name, root)


def test_external_archive_is_separate_from_the_checkout(tmp_path, monkeypatch):
    external = tmp_path / "external"
    monkeypatch.setenv("LLMOPS_EVIDENCE_DIR", str(external))
    assert evidence_root() == external
    assert evidence_root(ROOT) == ROOT / HISTORY
    assert source_path("evaluation/support-program-evidence/fixture.json") == external / "fixture.json"
    assert source_path(HISTORY + "fixture.json", ROOT) == ROOT / HISTORY / "fixture.json"


def test_archive_symlink_cannot_escape_checkout(tmp_path):
    root = tmp_path / "repo"
    target = root / HISTORY / "fixture.json"
    target.parent.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text("untrusted")
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="escapes repository"):
        source_path("evaluation/support-program-evidence/fixture.json", root)


@pytest.fixture
def bundler():
    return runpy.run_path(str(ROOT / "infrastructure/llmops/scripts/bundle_runner_inputs.py"))


def test_archive_is_checked_separately_from_the_runner_bundle(tmp_path, bundler):
    fixture = b'{"fixture":true}\n'
    capture = b'{"capture":true}\n'
    data = tmp_path / HISTORY
    (data / "runs/example").mkdir(parents=True)
    (data / "fixture.json").write_bytes(fixture)
    (data / "runs/example/capture.json").write_bytes(capture)

    def digest(raw):
        return hashlib.sha256(raw).hexdigest()

    catalog = [{
        "id": "example", "fixture": "fixture.json", "fixture_sha256": digest(fixture),
        "captures": [{"id": "capture", "path": "runs/example/capture.json"}],
    }]
    release = {"datasets": {"example": {
        "fixture_sha256": digest(fixture), "captures": {"capture": digest(capture)},
    }}}
    owner = tmp_path / bundler["CONTRACTS"]
    owner.mkdir(parents=True)
    (owner / "capture_catalog.json").write_text(json.dumps(catalog))
    (owner / "execution_release.json").write_text(json.dumps(release))
    for logical in bundler["METADATA"]:
        source = tmp_path / bundler["METADATA_SOURCES"].get(logical, logical)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("metadata")
    assert bundler["verify_history"](tmp_path) == 2
    (data / "fixture.json").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="Registered evaluation input differs"):
        bundler["verify_history"](tmp_path)
    data.rename(tmp_path / "unavailable")
    assert bundler["bundle"](tmp_path) == len(bundler["METADATA"])
    assert not list((owner / "_inputs").rglob("*.json"))


def test_archive_matches_retired_catalog(bundler):
    assert bundler["verify_history"](ROOT) == 9
