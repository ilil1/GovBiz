import pytest

from app import korean_pii
from app.ai_guardrails import mask_tool_text, personal_data
from app.assistant_agent.tools import sanitize


@pytest.mark.parametrize("text", [
    "서울시 강남구에서 지원합니다.", "서울경제진흥원에서 운영합니다.",
    "신청자 이름을 어디에 적나요?", "공고 번호 123456789012입니다.",
    "행사장: 서울시 강남구 가상로 55",
])
def test_public_context(text):
    assert not personal_data(text)


@pytest.mark.parametrize("text", [
    "지원금과 자부담이 합산된 금액인가요?",
    "자부담 비율이 궁금합니다.",
    "보조금과 자부담을 합산해서 계산합니까?",
    "자부담이 100만 원인가요?",
])
def test_cost_sharing_is_not_a_person(text):
    assert not personal_data(text)
    assert sanitize(text) == text


def test_cost_sharing_preserves_person_context_and_other_names():
    text = "담당자 자부담 님이 지원금과 자부담을 정산합니다."
    assert mask_tool_text(text, compact=False) == "담당자 [이름] 님이 지원금과 자부담을 정산합니다."
    text = "지원금과 자부담이 합산된 금액인가요? 담당자는 김민지입니다."
    assert sanitize(text) == "지원금과 자부담이 합산된 금액인가요? 담당자는 [이름]입니다."


def test_private_address_and_account_context():
    assert sanitize("집 주소는 서울시 마포구 예시길 123입니다.") == "집 주소는 [상세주소]입니다."
    assert mask_tool_text("계좌번호 1000123456789") == "계좌번호 [계좌번호]"


def test_names_after_window_and_in_excerpt():
    text = "지원사업에 참여합니다. " * 80 + "신청자 김철수입니다."
    assert mask_tool_text(text).endswith("신청자 [이름]입니다.")
    assert "철수" not in mask_tool_text(text, span=(text.index("철수"), len(text)))


@pytest.mark.parametrize(("text", "expected"), [
    ("황도현과 유정아가 공동으로 신청했어요.", "[이름]과 [이름]가 공동으로 신청했어요."),
    ("김현우와 박지수와 강민지가 함께 신청했어요.", "[이름]와 [이름]와 [이름]가 함께 신청했어요."),
    ("공동 신청인 홍길동과 강준이 접수했습니다.", "공동 신청인 [이름]과 [이름]이 접수했습니다."),
    ("김주원과이수아가 공동으로 접수했습니다.", "[이름]과[이름]가 공동으로 접수했습니다."),
    ("김민지와 황보민지가 신청했습니다.", "[이름]와 [이름]가 신청했습니다."),
    ("김민지와 남궁민수입니다.", "[이름]와 [이름]입니다."),
    ("김민수와 담당자가 함께 신청합니다.", "[이름]와 담당자가 함께 신청합니다."),
])
def test_joint_applicants_mask_names_and_preserve_particles(text, expected):
    assert mask_tool_text(text, compact=False) == expected
    assert sanitize(text) == expected


def test_model_error_does_not_return_unchecked_text(monkeypatch):
    def unavailable():
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(korean_pii, "load_model", unavailable)
    with pytest.raises(RuntimeError, match="unavailable"):
        mask_tool_text("신청자 김철수입니다.")
