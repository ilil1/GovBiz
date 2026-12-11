"""Ops가 사용하는 Prefect 평가 Deployment를 등록하고 실행 요청을 기다린다.

저장소 루트에서: uv run --project pipelines --locked python -m pipelines.serve
"""

import os
from pathlib import Path
from threading import Event, Thread

from prefect import serve as serve_deployments
from prefect.types.entrypoint import EntrypointType

from pipelines.flows.support_program_evidence.flows import evaluate_saved_capture
from support_program_evidence.integrations.journal import replay_periodically


def main():
    stop = Event()
    worker = None
    if os.environ.get("LLMOPS_ARTIFACT_MODE", "database") == "database":
        root = Path(os.environ.get("LLMOPS_RESULTS_DIR", Path.cwd() / "work/llmops-ops")).resolve()
        worker = Thread(target=replay_periodically, args=(stop, root), daemon=True)
        worker.start()
    try:
        serve_deployments(
            evaluate_saved_capture.to_deployment(name="saved-capture", entrypoint_type=EntrypointType.MODULE_PATH),
            limit=1,
        )
    finally:
        stop.set()
        if worker is not None:
            worker.join(timeout=5)


if __name__ == "__main__":
    main()
