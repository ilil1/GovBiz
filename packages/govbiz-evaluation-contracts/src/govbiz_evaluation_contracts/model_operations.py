"""고정 근거 평가의 문항별 호출 순서와 예약 상한. 실행기와 Ops가 함께 사용한다."""

MAX_INPUT_TOKENS = 32768
MAX_OUTPUT_TOKENS = 2000
DEEPEVAL_VERSION = "4.3.7"
JUDGE_STAGES = (
    ("faithfulness", ("truths", "claims", "verdicts")),
    ("answer_relevancy", ("statements", "verdicts")),
)


def judge_slots(metric, case_count):
    """답변 생성 한 번씩에 이어지는 지표별 시작 순번과 판정 단계."""
    start = case_count
    for kind, stages in JUDGE_STAGES:
        if kind == metric:
            return start, stages
        start += case_count * len(stages)
    raise ValueError("지원하지 않는 평가 지표입니다.")


def model_operations(case_ids, config, *, include_answers=True):
    """답변 생성 후 지표별로 모든 문항을 판정한다. 과거 판정 전용 기록에는 생성이 없다."""
    limits = {"model": config["model"], "max_output_tokens": config["max_output_tokens"]}
    if "max_input_tokens" in config:
        limits["max_input_tokens"] = config["max_input_tokens"]
    operations = []
    if include_answers:
        operations.extend(
            {"id": f"answer:{case}", "kind": "answer", "case_id": case, **limits} for case in case_ids
        )
    for kind, stages in JUDGE_STAGES:
        if config.get(f"{kind}_enabled") is True:
            if "max_input_tokens" not in limits:
                raise ValueError("AI 판정에는 호출별 입력 한도가 필요합니다.")
            operations.extend(
                {"id": f"{kind}:{case}:{stage}", "kind": kind, "case_id": case, **limits}
                for case in case_ids
                for stage in stages
            )
    return operations
