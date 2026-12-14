"""Retired evaluation scopes must not enter the fixed-answer runner."""

from copy import deepcopy

import pytest
from govbiz_evaluation_contracts.execution_spec import profile, read_release


def test_retired_scope_cannot_create_a_new_profile():
    release = deepcopy(read_release())
    identifier = next(iter(release["datasets"]))
    release["datasets"][identifier]["evaluation_scope"] = "source-chunks-retrieval-answer"
    with pytest.raises(ValueError, match="Retired evaluation scope"):
        profile(release, identifier, "replay", {})


def test_prefect_only_exposes_fixed_answer_deployment(monkeypatch):
    from pipelines import serve

    deployments = []
    monkeypatch.setattr(serve.evaluate_saved_capture, "to_deployment", lambda **kw: kw["name"])
    monkeypatch.setattr(serve.evaluate_scheduled_answer, "to_deployment", lambda **kw: kw["name"])
    monkeypatch.setattr(serve, "serve_deployments", lambda *items, **kw: deployments.extend(items))
    serve.main()
    assert deployments == ["answer-evaluation", "scheduled-answer-evaluation"]
