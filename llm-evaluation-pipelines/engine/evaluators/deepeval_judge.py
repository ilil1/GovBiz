"""두 DeepEval 지표의 공통 호출 승인, 영수증 기록, 정산과 중간 저장."""

import asyncio
from hashlib import sha256
from importlib.metadata import version
import json
from math import isfinite
import os
from pathlib import Path

from govbiz_ai_runtime.config import DEFAULT_LLM_MODEL_TIMEOUT_SECONDS
from govbiz_evaluation_contracts.model_operations import (
    DEEPEVAL_VERSION,
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    judge_slots,
)

VERDICT_REASON_INSTRUCTION = "Write every verdict reason in Korean."


def judge_settings(model, metric):
    return {
        "library": "deepeval",
        "version": DEEPEVAL_VERSION,
        "metric": metric,
        "model": model,
        "include_reason": False,
        "async_mode": False,
        "eval_mode": "llm",
        "max_input_tokens": MAX_INPUT_TOKENS,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "max_retries": 0,
        "verdict_reason_instruction": VERDICT_REASON_INSTRUCTION,
        "reasoning_effort": "none",
    }


def judge_fingerprint(settings):
    return sha256(json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _save(path, capture, budget):
    temporary = path.with_suffix(".json.partial")
    temporary.write_text(
        json.dumps(capture, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)
    artifacts = getattr(budget, "artifacts", None)
    if artifacts is not None:
        artifacts.put("capture/capture.json", path.read_bytes())


def run_judge(prepared, capture, output_dir, budget, settings, client, *, field, measure):
    """미측정 문항도 해당 순번을 비워 두어 Ops의 호출 명세와 순서를 맞춘다."""
    if budget is None or not capture.get("completed") or len(capture["cases"]) != len(prepared):
        raise ValueError("DeepEval requires completed answers and an active budget")
    model, kind = settings["model"], settings["metric"]
    sequence_base, stages = judge_slots(kind, len(prepared))
    if version("deepeval") != DEEPEVAL_VERSION:
        raise ValueError("DeepEval version differs from approved version")
    # DeepEval은 기본적으로 익명 통계를 전송하고 dotenv를 읽는다. 평가 자료 외 전송을 막는다.
    os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
    os.environ["DEEPEVAL_DISABLE_DOTENV"] = "1"
    from deepeval.models import DeepEvalBaseLLM
    from openai import OpenAI

    if not hasattr(output_dir, "files"):
        output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "capture.json"
    score_field = "semantic" + field[0].upper() + field[1:]
    capture[field + "Judge"] = settings
    capture[field + "JudgeSha256"] = judge_fingerprint(settings)
    capture[field + "Completed"] = False
    _save(output, capture, budget)
    client = client or OpenAI(
        api_key=os.environ["OPENAI_API_KEY"],
        base_url="https://api.openai.com/v1",
        max_retries=0,
        timeout=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
    )

    class ApprovedJudge(DeepEvalBaseLLM):
        def __init__(self, case_id, case_index):
            self.case_id, self.case_index, self.stage = case_id, case_index, 0
            super().__init__(model=model)

        def load_model(self):
            return None

        def get_model_name(self):
            return model

        async def a_generate(self, *args, **kwargs):
            raise RuntimeError("Concurrent DeepEval calls are not approved")

        def generate(self, prompt, schema=None):
            if not isinstance(prompt, str) or schema is None or self.stage >= len(stages):
                raise ValueError("Unexpected DeepEval model request")
            stage = stages[self.stage]
            if schema.__name__.lower() != stage:
                raise ValueError("Unexpected DeepEval evaluation step")
            if stage == "verdicts":
                prompt = f"{prompt}\n\n{VERDICT_REASON_INSTRUCTION}"
            sequence = sequence_base + self.case_index * len(stages) + self.stage
            operation = f"{kind}:{self.case_id}:{stage}"
            payload = {
                "model": model,
                "input": prompt,
                "text": {"format": {"type": "json_object"}},
                "reasoning": {"effort": "none"},
            }
            token_response = client.responses.input_tokens.with_raw_response.count(
                **payload,
                timeout=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
            ).http_response.json()
            tokens = token_response.get("input_tokens") if isinstance(token_response, dict) else None
            if (
                not isinstance(token_response, dict)
                or token_response.get("object") != "response.input_tokens"
                or type(tokens) is not int
                or not 0 <= tokens <= MAX_INPUT_TOKENS
            ):
                raise ValueError("DeepEval input token count is missing or exceeds the approved limit")
            asyncio.run(
                budget.authorize(
                    sequence, model, MAX_OUTPUT_TOKENS, operation_id=operation, input_token_count=tokens
                )
            )
            self.stage += 1
            response = client.responses.with_raw_response.create(
                **payload,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                store=False,
                timeout=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
            )
            body = response.http_response.json()
            status = response.http_response.status_code
            budget.record_usage_receipt(output_dir, sequence, model, MAX_OUTPUT_TOKENS, status, body)
            raw_usage = body.get("usage") if isinstance(body, dict) else None
            usage = (
                {key: raw_usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens")}
                if isinstance(raw_usage, dict)
                else None
            )
            asyncio.run(budget.settle(sequence, usage, operation_id=operation))
            if status != 200 or not isinstance(body, dict) or body.get("status") != "completed":
                raise ValueError("DeepEval model response was not completed")
            parsed = response.parse()
            return schema.model_validate_json(parsed.output_text)

    for index, ((case, request), record) in enumerate(zip(prepared, capture["cases"], strict=True)):
        if record.get("caseId") != case["id"] or record.get("outcome") != "success":
            raise ValueError("DeepEval answer does not match the selected case")
        answer = record["response"].get("answer")
        score, reasons = None, []
        if isinstance(answer, str) and answer.strip():
            metric, statements = measure(ApprovedJudge(case["id"], index), request, answer)
            # 판정할 주장이나 문장이 없으면 만점이나 0점 대신 미측정으로 기록한다.
            if statements:
                score = metric.score
                if (
                    type(score) not in (int, float)
                    or not isfinite(score)
                    or not 0 <= score <= 1
                    or len(metric.verdicts) != len(statements)
                ):
                    raise ValueError(f"Invalid DeepEval {kind} result")
            reasons = [
                v.reason[:2000] for v in metric.verdicts if isinstance(v.reason, str) and v.reason.strip()
            ]
        record[score_field] = score
        record[score_field + "Reasons"] = reasons
        _save(output, capture, budget)
    capture[field + "Completed"] = True
    _save(output, capture, budget)
    return capture
