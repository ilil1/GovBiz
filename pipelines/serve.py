"""Ops가 사용하는 Prefect 평가 Deployment를 등록하고 실행 요청을 기다린다.

저장소 루트에서: uv run --project pipelines --locked python -m pipelines.serve
"""

from prefect import serve as serve_deployments
from prefect.types.entrypoint import EntrypointType

from pipelines.flows.support_program_evidence.flows import evaluate_saved_capture


def main():
    serve_deployments(
        evaluate_saved_capture.to_deployment(name="saved-capture", entrypoint_type=EntrypointType.MODULE_PATH),
        limit=1,
    )


if __name__ == "__main__":
    main()
