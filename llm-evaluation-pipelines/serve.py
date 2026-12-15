"""Ops가 사용하는 Prefect 평가 Deployment를 등록하고 실행 요청을 기다린다.

uv run --project llm-evaluation-pipelines --locked --no-editable govbiz-orchestration
"""

import logging
import os
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

from govbiz_evaluation_contracts.execution_webhook import PATH, notification_token
from pipelines.orchestration.flows import evaluate_saved_capture, evaluate_scheduled_answer
from prefect import get_client
from prefect import serve as serve_deployments
from prefect.blocks.webhook import Webhook
from prefect.events.actions import CallWebhook
from prefect.events.schemas.automations import AutomationCore, EventTrigger
from prefect.types.entrypoint import EntrypointType
from support_program_evidence.integrations.journal import replay_periodically

AUTOMATION_NAME = "govbiz-evaluation-status"
MANUAL = "answer-evaluation"
SCHEDULED = "scheduled-answer-evaluation"


def configure_status_webhook(*, enabled, ops_url="", shared_key=""):
    """두 평가 Deployment의 상태가 바뀌면 Ops에 실행 ID만 알린다."""
    with get_client(sync_client=True) as client:
        existing = client.read_automations_by_name(AUTOMATION_NAME)
        if len(existing) > 1:
            raise ValueError("평가 상태 자동화가 중복 등록되어 있습니다.")
        if not enabled:
            if existing and existing[0].enabled:
                client.pause_automation(existing[0].id)
            return
        origin = urlsplit(ops_url)
        if (
            origin.scheme not in {"http", "https"}
            or not origin.hostname
            or origin.username is not None
            or origin.password is not None
            or origin.path not in {"", "/"}
            or origin.query
            or origin.fragment
        ):
            raise ValueError("Ops API의 기본 주소를 확인하세요.")
        token = notification_token(shared_key)
        block_id = Webhook(
            url=ops_url.rstrip("/") + PATH,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        ).save(AUTOMATION_NAME, overwrite=True)
        # Prefect 갱신 요청은 명시하지 않은 기본값을 생략하므로 type과 posture를 지정한다.
        automation = AutomationCore(
            name=AUTOMATION_NAME,
            enabled=True,
            trigger=EventTrigger(
                type="event",
                posture="Reactive",
                expect={"prefect.flow-run.*"},
                match={
                    "prefect.state-type": [
                        "RUNNING",
                        "CANCELLING",
                        "COMPLETED",
                        "FAILED",
                        "CANCELLED",
                        "CRASHED",
                    ]
                },
                match_related={
                    "prefect.resource.role": "deployment",
                    "prefect.resource.name": [MANUAL, SCHEDULED],
                },
                for_each={"prefect.resource.id"},
            ),
            actions=[
                CallWebhook(
                    type="call-webhook",
                    block_document_id=block_id,
                    payload=(
                        '{"execution_id":"'
                        "{{ event.resource['prefect.resource.id'] "
                        "| replace('prefect.flow-run.', '') }}"
                        '"}'
                    ),
                )
            ],
        )
        if existing:
            client.update_automation(existing[0].id, automation)
        else:
            client.create_automation(automation)


def main():
    webhook = os.environ.get("LLMOPS_EXECUTION_WEBHOOK_ENABLED")
    if webhook is not None:
        try:
            configure_status_webhook(
                enabled=webhook.lower() in {"true", "1", "on", "yes"},
                ops_url=os.environ.get("LLMOPS_OPS_API_URL", ""),
                shared_key=os.environ.get("LLMOPS_BUDGET_TOKEN", ""),
            )
        except Exception as error:
            # 등록 오류가 평가 접수까지 중단시키거나 인증 헤더를 로그에 남기지 않도록 한다.
            logging.getLogger(__name__).error(
                "상태 알림 등록 실패(%s). ops-sync가 누락 상태를 복구합니다.", type(error).__name__
            )
    stop = Event()
    root = Path(os.environ.get("LLMOPS_RESULTS_DIR", Path.cwd() / "work/llmops-ops")).resolve()
    worker = Thread(target=replay_periodically, args=(stop, root), daemon=True)
    worker.start()
    try:
        serve_deployments(
            evaluate_saved_capture.to_deployment(
                name=MANUAL, entrypoint_type=EntrypointType.MODULE_PATH
            ),
            evaluate_scheduled_answer.to_deployment(
                name=SCHEDULED,
                entrypoint_type=EntrypointType.MODULE_PATH,
            ),
            limit=1,
        )
    finally:
        stop.set()
        worker.join(timeout=5)


if __name__ == "__main__":
    main()
