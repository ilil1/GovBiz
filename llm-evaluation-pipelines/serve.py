"""Ops가 사용하는 Prefect 평가 Deployment를 등록하고 실행 요청을 기다린다.

저장소 루트에서: uv run --project llm-evaluation-pipelines --locked --no-editable govbiz-orchestration
"""

import os
from pathlib import Path
from threading import Event, Thread

from prefect import serve as serve_deployments
from prefect.types.entrypoint import EntrypointType

from pipelines.orchestration.flows import evaluate_saved_capture, evaluate_scheduled_answer
from support_program_evidence.integrations.journal import replay_periodically


def main():
    stop = Event()
    root = Path(os.environ.get("LLMOPS_RESULTS_DIR", Path.cwd() / "work/llmops-ops")).resolve()
    worker = Thread(target=replay_periodically, args=(stop, root), daemon=True)
    worker.start()
    try:
        serve_deployments(
            evaluate_saved_capture.to_deployment(name="answer-evaluation", entrypoint_type=EntrypointType.MODULE_PATH),
            evaluate_scheduled_answer.to_deployment(
                name="scheduled-answer-evaluation", entrypoint_type=EntrypointType.MODULE_PATH,
            ),
            limit=1,
        )
    finally:
        stop.set()
        worker.join(timeout=5)


if __name__ == "__main__":
    main()
