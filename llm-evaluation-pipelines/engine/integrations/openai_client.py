"""문항 생성과 AI 판정에서 OpenAI 요청 전에 예산을 승인받고 응답 사용량을 정산한다."""

import asyncio
import os

from govbiz_ai_runtime.config import DEFAULT_LLM_MODEL_TIMEOUT_SECONDS
from govbiz_evaluation_contracts.model_operations import MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS


def create_client():
    from openai import OpenAI

    return OpenAI(
        api_key=os.environ["OPENAI_API_KEY"],
        base_url="https://api.openai.com/v1",
        max_retries=0,
        timeout=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
    )


def request_json_text(
    client, budget, output_dir, model, sequence, operation, prompt, *,
    instructions=None, output_limit=MAX_OUTPUT_TOKENS, output_format=None,
):
    """승인된 단일 요청의 JSON 원문을 반환한다. 응답 스키마는 호출한 평가 단계에서 검사한다."""
    payload = {
        "model": model,
        "input": prompt,
        "text": {"format": output_format or {"type": "json_object"}},
        "reasoning": {"effort": "none"},
    }
    if instructions:
        payload["instructions"] = instructions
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
        raise ValueError("OpenAI input token count is missing or exceeds the approved limit")
    asyncio.run(
        budget.authorize(
            sequence, model, output_limit, operation_id=operation, input_token_count=tokens
        )
    )
    response = client.responses.with_raw_response.create(
        **payload,
        max_output_tokens=output_limit,
        store=False,
        timeout=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
    )
    body = response.http_response.json()
    status = response.http_response.status_code
    budget.record_usage_receipt(output_dir, sequence, model, output_limit, status, body)
    raw_usage = body.get("usage") if isinstance(body, dict) else None
    usage = (
        {key: raw_usage.get(key) for key in ("input_tokens", "output_tokens", "total_tokens")}
        if isinstance(raw_usage, dict)
        else None
    )
    asyncio.run(budget.settle(sequence, usage, operation_id=operation))
    if status != 200 or not isinstance(body, dict) or body.get("status") != "completed":
        raise ValueError("OpenAI model response was not completed")
    return response.parse().output_text
