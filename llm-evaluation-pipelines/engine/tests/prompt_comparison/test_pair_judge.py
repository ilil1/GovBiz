import json
from copy import deepcopy

import pytest
from govbiz_evaluation_contracts.model_operations import paired_verdict
from support_program_evidence.prompt_comparison.pair_judge import compare_answers
from test_faithfulness import FakeBudget, FakeClient, input_case


def test_position_bias_and_disputed_conditions_remain_unmeasured(tmp_path):
    prepared, capture = input_case()
    case, request = prepared[0]
    case.update(referenceFacts=["강원 기업"], forbiddenClaims=["서울 기업도 가능"], question=request.question)
    capture.update(judgeModel="judge", model="model", fixtureSha256="fixed", promptSha256="after", caseIds=["case-1"])
    capture["cases"][0]["requestSha256"] = "same"
    old = deepcopy(capture)
    old["promptSha256"] = "before"
    budget = FakeBudget()
    vote = {"winner": "A", "A": {"facts": [True], "violations": [False]},
            "B": {"facts": [False], "violations": [False]}}
    client = FakeClient([vote, vote], budget)
    compare_answers(prepared, json.dumps(old).encode(), capture, tmp_path, budget, {"max_model_calls": 8}, client)
    assert [e[0] for e in budget.events] == ["authorize", "receipt", "settle"] * 2
    assert [e[2] for e in budget.events if e[0] == "authorize"] == ["pair:case-1:ab", "pair:case-1:ba"]
    result = capture["cases"][0]["pairVerdict"]
    assert json.loads((tmp_path / "capture.json").read_bytes()) == capture
    assert result["winner"] == "uncertain"
    assert result["after"] == result["before"] == {"facts": [None], "violations": [False]}
    with pytest.raises(ValueError):
        paired_verdict([vote, {**vote, "B": {"facts": [1], "violations": [False]}}], case)
    old["fixtureSha256"] = "different"
    with pytest.raises(ValueError):
        compare_answers(prepared, json.dumps(old).encode(), capture, tmp_path, budget, {"max_model_calls": 8}, client)
    assert len(client.prompts) == 2
