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
    experiment = config.get("experiment")
    if experiment:
        limits["model"] = experiment["judge_model"]
    for kind, stages in JUDGE_STAGES:
        if config.get(f"{kind}_enabled") is True:
            if "max_input_tokens" not in limits:
                raise ValueError("AI 판정에는 호출별 입력 한도가 필요합니다.")
            operations.extend(
                {"id": f"{kind}:{case}:{stage}", "kind": kind, "case_id": case, **limits}
                for case in case_ids
                for stage in stages
            )
    if experiment and experiment["before_id"]:
        for case in case_ids:
            for order in ("ab", "ba"):
                operations.append({"id": f"pair:{case}:{order}", "kind": "pair", "case_id": case, **limits})
    return operations


def paired_verdict(votes, case):
    """두 판정의 표시 순서를 복원하고 일치한 항목만 집계한다."""
    if not isinstance(votes, list) or len(votes) != 2:
        raise ValueError("두 방향의 비교 결과가 필요합니다.")
    winners = []
    for vote, sides in zip(votes, (("before", "after"), ("after", "before")), strict=True):
        if not isinstance(vote, dict) or vote.get("winner") not in ("A", "B", "tie"):
            raise ValueError("잘못된 비교 결과입니다.")
        winners.append(dict(A=sides[0], B=sides[1], tie="tie")[vote["winner"]])
        for side in ("A", "B"):
            result = vote.get(side)
            for key, field in (("facts", "referenceFacts"), ("violations", "forbiddenClaims")):
                values = result.get(key) if isinstance(result, dict) else None
                if (not isinstance(values, list) or len(values) != len(case[field])
                        or any(type(value) is not bool for value in values)):
                    raise ValueError("비교 판정 항목이 문항의 조건과 다릅니다.")
    output = {"winner": winners[0] if winners[0] == winners[1] else "uncertain"}
    for side, first, second in (("before", "A", "B"), ("after", "B", "A")):
        output[side] = {
            key: [a if a == b else None for a, b in zip(votes[0][first][key], votes[1][second][key], strict=True)]
            for key in ("facts", "violations")
        }
    return output
