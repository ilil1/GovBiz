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


@pytest.mark.parametrize("mode", ["recovery", "judge"])
def test_retired_actions_cannot_create_a_spec_or_claim_an_execution(monkeypatch, mode):
    from uuid import uuid4
    from pipelines.orchestration import flows

    release = read_release()
    dataset = next(iter(release["datasets"]))
    with pytest.raises(ValueError, match="Unsupported evaluation mode"):
        profile(release, dataset, mode, {})
    monkeypatch.setattr(flows, "ArtifactClient", lambda *args: pytest.fail("unexpected claim"))
    for requested, config in [
        (mode, None),
        (mode, {"source_run_id": str(uuid4())}),
        ("live", {"source_run_id": str(uuid4())}),
        ("replay", {"source_run_id": str(uuid4())}),
    ]:
        with pytest.raises(ValueError, match="Unsupported evaluation mode"):
            flows.evaluate_saved_capture.fn(
                str(uuid4()), dataset, execution_mode=requested, recovery_config=config
            )
