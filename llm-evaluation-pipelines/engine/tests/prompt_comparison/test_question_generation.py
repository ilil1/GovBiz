"""실제 OpenAI 요청 없이 문항 생성·검증 입력과 예산 승인을 검사한다."""

from copy import deepcopy
import json

import pytest

from govbiz_evaluation_contracts.question_materials import (
    CHECKS, KINDS, draft_error, material_error, preparation_operations,
)
from support_program_evidence.prompt_comparison.question_generation import generate_materials
from test_faithfulness import FakeBudget, FakeClient


SOURCE = {"title": "강원 사업", "chunks": ["강원 중소기업", "온라인 신청"], "url": "https://example.org"}
DRAFT = {"questions": [
    {"type": kind, "question": f"강원 사업 질문 {index}?", "answer": "기대 답변", "facts": ["조건"],
     "forbidden": ["틀린 주장"], "evidence": [
         {"chunk": i, "quote": text} for i, text in enumerate(SOURCE["chunks"][:count])
     ]}
    for index, (kind, count) in enumerate(zip(KINDS, (1, 1, 2, 0), strict=True))
]}
REVIEW = {"checks": [{"type": kind, **dict.fromkeys(CHECKS, True)} for kind in KINDS]}


def test_distinct_calls_and_no_verification_of_fabricated_quote(tmp_path):
    first = deepcopy(DRAFT)
    first["questions"][0]["evidence"][0]["quote"] = "다른 지역"
    budget = FakeBudget()
    requests = []

    class Client(FakeClient):
        def create(self, **kwargs):
            requests.append(kwargs)
            return super().create(**kwargs)

    client = Client([first, DRAFT, REVIEW], budget)
    operations = preparation_operations(2, "author", "validator")
    result = generate_materials([SOURCE, SOURCE], operations, budget, tmp_path, client=client)
    assert [material_error(SOURCE, doc) for doc in result["documents"]] == ["EVIDENCE", None]
    assert [e[2] for e in budget.events if e[0] == "authorize"] == [
        "material:0:generate", "material:1:generate", "material:1:verify"
    ]
    assert [e[0] for e in budget.events] == ["authorize", "receipt", "settle"] * 3
    assert [r["model"] for r in requests] == ["author", "author", "validator"]
    assert [r["max_output_tokens"] for r in requests] == [6000, 6000, 2000]
    assert all(r["text"]["format"]["strict"] and not r["store"] for r in requests)
    assert requests[1]["instructions"] != requests[2]["instructions"]
    original = {"title": SOURCE["title"], "chunks": SOURCE["chunks"]}
    assert json.loads(client.prompts[1]) == original
    assert json.loads(client.prompts[2]) == {**original, "draft": DRAFT}


@pytest.mark.parametrize("index,change,code", [
    (1, {"question": "강원 사업 질문 0!"}, "DUPLICATE"),
    (1, {"facts": []}, "RUBRIC"),
    (1, {"forbidden": ["조건"]}, "RUBRIC"),
    (0, {"evidence": [{"chunk": 1, "quote": "강원 중소기업"}]}, "EVIDENCE"),
    (2, {"evidence": [{"chunk": 0, "quote": "강원 중소기업"}]}, "REASONING"),
    (3, {"evidence": [{"chunk": 1, "quote": "온라인 신청"}]}, "EVIDENCE"),
])
def test_invalid_material(index, change, code):
    draft = deepcopy(DRAFT)
    draft["questions"][index].update(change)
    assert draft_error(SOURCE, draft) == code


@pytest.mark.parametrize("check", CHECKS)
def test_all_review_fields_require_explicit_approval(check):
    review = deepcopy(REVIEW)
    review["checks"][3][check] = 1
    assert material_error(SOURCE, {"draft": DRAFT, "review": review}) == "CHECK_FAILED"
