"""실행기와 Ops가 공통으로 적용하는 공고별 문항, 원문 인용 및 검증 판정 계약."""

import re
from unicodedata import category, normalize

from .execution_spec import digest
from .model_operations import MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS, model_operations

KINDS = ("fact", "eligibility", "reasoning", "insufficient")
CHECKS = ("specific", "answer", "facts", "forbidden", "evidence")
GENERATION_LIMIT = 6000
VERIFICATION_LIMIT = 2000
MAX_DOCUMENTS = 15
MAX_BODY = 14000


def preparation_operations(count, model, judge_model):
    if type(count) is not int or not 1 <= count <= MAX_DOCUMENTS:
        raise ValueError("공고 수를 확인하세요.")
    return [
        {"id": f"material:{index}:{stage}", "kind": stage, "model": selected,
         "max_input_tokens": MAX_INPUT_TOKENS, "max_output_tokens": limit}
        for index in range(count)
        for stage, selected, limit in (
            ("generate", model, GENERATION_LIMIT), ("verify", judge_model, VERIFICATION_LIMIT)
        )
    ]


def experiment_capacity(count, repeats, model, judge_model):
    """자료는 한 번 만들며 두 버전의 비교에 필요한 최대량까지 미리 확보한다."""
    if type(repeats) is not int or not 1 <= repeats <= 3:
        raise ValueError("반복 횟수를 확인하세요.")
    prep = preparation_operations(count, model, judge_model)
    base = {
        "model": model, "max_input_tokens": MAX_INPUT_TOKENS, "max_output_tokens": MAX_OUTPUT_TOKENS,
        "faithfulness_enabled": True, "answer_relevancy_enabled": True,
    }
    per_case = sum(len(model_operations(["Q"], {
        **base, "experiment": {"judge_model": judge_model, "before_id": partner}
    })) for partner in (None, "before"))
    comparison_calls = count * len(KINDS) * repeats * per_case
    calls = len(prep) + comparison_calls
    return {
        "calls": calls, "input_tokens": calls * MAX_INPUT_TOKENS,
        "output_tokens": sum(item["max_output_tokens"] for item in prep) + comparison_calls * MAX_OUTPUT_TOKENS,
    }


def preparation_spec(count, repeats, model, judge_model, sources_sha256, pipeline):
    capacity = experiment_capacity(count, repeats, model, judge_model)
    return {
        "execution_mode": "prepare",
        "sources_sha256": sources_sha256,
        "pipeline": pipeline,
        "model_operations": preparation_operations(count, model, judge_model),
        "capacity": capacity,
        "live_config": {
            "model": model, "judge_model": judge_model, "documents": count, "repeats": repeats,
            "max_input_tokens": MAX_INPUT_TOKENS, "max_output_tokens": GENERATION_LIMIT,
            "max_model_calls": capacity["calls"],
        },
    }


def check_preparation(spec, fingerprint, config):
    if not isinstance(spec, dict) or not isinstance(config, dict) or digest(spec) != fingerprint:
        raise ValueError("문항 생성 명세가 일치하지 않습니다.")
    expected = preparation_spec(config.get("documents"), config.get("repeats"), config.get("model"),
                                config.get("judge_model"), spec.get("sources_sha256"), spec.get("pipeline"))
    if spec != expected or spec["live_config"] != config:
        raise ValueError("문항 생성 호출 조건이 다릅니다.")
    return spec["model_operations"]


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value
            and not any(category(c).startswith("C") and c not in "\n\t" for c in value))


def _key(value):
    return re.sub(r"[\W_]+", "", normalize("NFKC", value).lower())


def draft_error(source, draft):
    """인용은 지정한 원문 문단에서 실제로 연속하는 문자열이어야 한다."""
    if not isinstance(draft, dict) or set(draft) != {"questions"}:
        return "FORMAT"
    questions = draft["questions"]
    if not isinstance(questions, list) or len(questions) != len(KINDS):
        return "INCOMPLETE"
    seen = set()
    for kind, row in zip(KINDS, questions, strict=True):
        if not isinstance(row, dict) or set(row) != {
            "type", "question", "answer", "facts", "forbidden", "evidence"
        } or row["type"] != kind:
            return "FORMAT"
        if not _text(row["question"], 500) or not _text(row["answer"], 1200):
            return "FORMAT"
        key = _key(row["question"])
        if not key or key in seen:
            return "DUPLICATE"
        seen.add(key)
        for field in ("facts", "forbidden"):
            items = row[field]
            if (not isinstance(items, list) or not 1 <= len(items) <= 5
                    or not all(_text(text, 450) and _key(text) for text in items)
                    or len({_key(text) for text in items}) != len(items)):
                return "RUBRIC"
        if {_key(text) for text in row["facts"]} & {_key(text) for text in row["forbidden"]}:
            return "RUBRIC"
        evidence = row["evidence"]
        if not isinstance(evidence, list) or len(evidence) > 5:
            return "EVIDENCE"
        if (kind == "insufficient") != (not evidence):
            return "EVIDENCE"
        quotes = []
        for entry in evidence:
            if not isinstance(entry, dict) or set(entry) != {"chunk", "quote"}:
                return "EVIDENCE"
            chunk, quote = entry["chunk"], entry["quote"]
            if (type(chunk) is not int or not 0 <= chunk < len(source["chunks"])
                    or not _text(quote, 600) or len(_key(quote)) < 2
                    or quote not in source["chunks"][chunk] or quote in quotes):
                return "EVIDENCE"
            quotes.append(quote)
        if kind == "reasoning" and (len(quotes) < 2 or any(
            a in b for a in quotes for b in quotes if a != b
        )):
            return "REASONING"
    return None


def material_error(source, result):
    if not isinstance(result, dict) or set(result) != {"draft", "review"}:
        return "FORMAT"
    error = draft_error(source, result["draft"])
    if error:
        return error
    review = result["review"]
    if not isinstance(review, dict) or set(review) != {"checks"}:
        return "CHECK_FAILED"
    rows = review["checks"]
    if not isinstance(rows, list) or len(rows) != len(KINDS):
        return "CHECK_FAILED"
    for kind, row in zip(KINDS, rows, strict=True):
        if (not isinstance(row, dict) or set(row) != {"type", *CHECKS}
                or row["type"] != kind or any(row[key] is not True for key in CHECKS)):
            return "CHECK_FAILED"
    return None
