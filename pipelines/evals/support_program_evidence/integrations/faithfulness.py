"""고정 근거와 답변을 승인된 OpenAI 호출로만 DeepEval에서 판정한다."""

import asyncio
from hashlib import sha256
from importlib.metadata import version
import json
from math import isfinite
import os
from pathlib import Path

from support_program_evidence.evaluators import evaluate

VERSION = "4.3.7"
MAX_INPUT_TOKENS = 32768
MAX_OUTPUT_TOKENS = 2000
STAGES = ("truths", "claims", "verdicts")
VERDICT_REASON_INSTRUCTION = "Write every verdict reason in Korean."


def judge_settings(model):
    return {
        "library": "deepeval", "version": VERSION, "metric": "faithfulness", "model": model,
        "include_reason": False, "async_mode": False, "eval_mode": "llm",
        "max_input_tokens": MAX_INPUT_TOKENS, "max_output_tokens": MAX_OUTPUT_TOKENS, "max_retries": 0,
        "verdict_reason_instruction": VERDICT_REASON_INSTRUCTION,
        "reasoning_effort": "none",
        "penalize_ambiguous_claims": True,
    }


def judge_fingerprint(settings):
    return sha256(json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _save(path, capture, budget):
    temporary = path.with_suffix(".json.partial")
    temporary.write_text(json.dumps(capture, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)
    artifacts = getattr(budget, "artifacts", None)
    if artifacts is not None:
        artifacts.put("capture/capture.json", path.read_bytes())


def evaluate_faithfulness(prepared, capture, output_dir, budget, model, *, client=None, sequence_base=None):
    """답변별 최대 3회. 호출 전 승인·사용량 영수증·정산에 실패하면 판정을 중단한다."""
    if budget is None or not capture.get("completed") or len(capture["cases"]) != len(prepared):
        raise ValueError("Faithfulness requires completed answers and an active budget")
    if sequence_base is None:
        sequence_base = len(prepared)
    if type(sequence_base) is not int or not 0 <= sequence_base <= 511:
        raise ValueError("Invalid approved operation sequence")
    if version("deepeval") != VERSION:
        raise ValueError("DeepEval version differs from approved version")
    # DeepEval은 기본적으로 익명 통계를 전송하고 dotenv를 읽는다. 평가 자료 외 전송을 막는다.
    os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
    os.environ["DEEPEVAL_DISABLE_DOTENV"] = "1"
    from deepeval.metrics import FaithfulnessMetric
    from deepeval.models import DeepEvalBaseLLM
    from deepeval.test_case import LLMTestCase
    from openai import OpenAI

    if not hasattr(output_dir, "files"):
        output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "capture.json"
    settings = judge_settings(model)
    capture["faithfulnessJudge"] = settings
    capture["faithfulnessJudgeSha256"] = judge_fingerprint(settings)
    capture["faithfulnessCompleted"] = False
    _save(output, capture, budget)
    client = client or OpenAI(api_key=os.environ["OPENAI_API_KEY"], base_url="https://api.openai.com/v1", max_retries=0,
                              timeout=evaluate.DEFAULT_LLM_MODEL_TIMEOUT_SECONDS)

    class ApprovedJudge(DeepEvalBaseLLM):
        def __init__(self, case_id, case_index):
            self.case_id, self.case_index, self.stage = case_id, case_index, 0
            super().__init__(model=model)

        def load_model(self):
            return None

        def get_model_name(self):
            return model

        async def a_generate(self, *args, **kwargs):
            raise RuntimeError("Concurrent faithfulness calls are not approved")

        def generate(self, prompt, schema=None):
            if not isinstance(prompt, str) or schema is None or self.stage >= len(STAGES):
                raise ValueError("Unexpected DeepEval model request")
            stage = STAGES[self.stage]
            if schema.__name__.lower() != stage:
                raise ValueError("Unexpected DeepEval evaluation step")
            if stage == "verdicts":
                prompt = f"{prompt}\n\n{VERDICT_REASON_INSTRUCTION}"
            sequence = sequence_base + self.case_index * len(STAGES) + self.stage
            operation = f"faithfulness:{self.case_id}:{stage}"
            payload = {"model": model, "input": prompt, "text": {"format": {"type": "json_object"}},
                       "reasoning": {"effort": "none"}}
            token_response = client.responses.input_tokens.with_raw_response.count(
                **payload, timeout=evaluate.DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
            ).http_response.json()
            tokens = token_response.get("input_tokens") if isinstance(token_response, dict) else None
            if token_response.get("object") != "response.input_tokens" or type(tokens) is not int or not 0 <= tokens <= MAX_INPUT_TOKENS:
                raise ValueError("DeepEval input token count is missing or exceeds the approved limit")
            asyncio.run(budget.authorize(sequence, model, MAX_OUTPUT_TOKENS,
                                         operation_id=operation, input_token_count=tokens))
            self.stage += 1
            response = client.responses.with_raw_response.create(
                **payload, max_output_tokens=MAX_OUTPUT_TOKENS, store=False,
                timeout=evaluate.DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
            )
            body = response.http_response.json()
            status = response.http_response.status_code
            budget.record_usage_receipt(output_dir, sequence, model, MAX_OUTPUT_TOKENS, status, body)
            raw_usage = body.get("usage") if isinstance(body, dict) else None
            usage = ({key: raw_usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens")}
                     if isinstance(raw_usage, dict) else None)
            asyncio.run(budget.settle(sequence, usage, operation_id=operation))
            if status != 200 or body.get("status") != "completed":
                raise ValueError("DeepEval model response was not completed")
            parsed = response.parse()
            return schema.model_validate_json(parsed.output_text)

    for index, ((case, request), record) in enumerate(zip(prepared, capture["cases"], strict=True)):
        if record.get("caseId") != case["id"] or record.get("outcome") != "success":
            raise ValueError("Faithfulness answer does not match the selected case")
        answer = record["response"].get("answer")
        if not isinstance(answer, str) or not answer.strip():
            record["semanticFaithfulness"] = None
            record["semanticFaithfulnessReasons"] = []
            _save(output, capture, budget)
            continue
        judge = ApprovedJudge(case["id"], index)
        metric = FaithfulnessMetric(model=judge, include_reason=False, async_mode=False, eval_mode="llm",
                                    penalize_ambiguous_claims=True)
        metric.measure(LLMTestCase(input=request.question, actual_output=answer,
                                   retrieval_context=[chunk.text for chunk in request.chunks]), _show_indicator=False)
        if not metric.claims:
            score = None  # DeepEval returns 1 for no claims; that is not evidence of a faithful answer.
        else:
            score = metric.score
            if type(score) not in (int, float) or not isfinite(score) or not 0 <= score <= 1 or len(metric.verdicts) != len(metric.claims):
                raise ValueError("Invalid DeepEval faithfulness result")
        record["semanticFaithfulness"] = score
        record["semanticFaithfulnessReasons"] = [v.reason[:2000] for v in metric.verdicts if isinstance(v.reason, str) and v.reason.strip()]
        _save(output, capture, budget)
    capture["faithfulnessCompleted"] = True
    _save(output, capture, budget)
    return capture
