"""평가 점수를 Langfuse에 등록하고 응답이 시간 초과된 점수만 조회한다."""

import time

import httpx
from langfuse.api.client import LangfuseAPI

from support_program_evidence.evaluators import evaluate
from govbiz_ai_runtime.config import LangfuseSettings
from support_program_evidence.reports.reporting import score_payloads


def publish_scores(result: dict, settings: LangfuseSettings) -> list[str]:
    return publish_payloads(score_payloads(result, settings), settings)


def wait_for_scores(client: LangfuseAPI, payloads: list[dict]) -> bool:
    """한 번에 조회할 점수의 ID·이름·값이 모두 일치할 때까지 기다린다."""
    expected = {item["id"]: item for item in payloads}
    deadline = time.monotonic() + 60
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            found = client.scores_v3.get_many_v3(
                id=",".join(expected), limit=100, fields="details,subject",
                request_options={"max_retries": 0, "timeout_in_seconds": min(20, remaining)},
            )
        except httpx.TimeoutException:
            pass
        else:
            actual = {score.id: (score.name, score.value) for score in found.data}
            if all(actual.get(key) == (item["name"], item["value"]) for key, item in expected.items()):
                return True
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    return False


def publish_payloads(payloads: list[dict], settings: LangfuseSettings) -> list[str]:
    evaluate.require(settings.enabled, "Langfuse must be explicitly enabled for publication")
    # 재전송 시 날짜가 달라지면 같은 ID라도 별도 점수가 될 수 있으므로 자동 POST 재시도는 하지 않는다.
    options = {"max_retries": 0, "timeout_in_seconds": 20}
    with httpx.Client(timeout=20) as transport:
        client = LangfuseAPI(username=settings.public_key, password=settings.secret_key,
                             base_url=settings.base_url, httpx_client=transport, timeout=20)

        for payload in payloads:
            try:
                receipt = client.scores.create(**payload, request_options=options)
            except httpx.TimeoutException:
                if not wait_for_scores(client, [payload]):
                    raise
            else:
                if receipt.id != payload["id"]:
                    raise RuntimeError("Langfuse returned a different score ID")
    return list(dict.fromkeys(payload["id"] for payload in payloads))
