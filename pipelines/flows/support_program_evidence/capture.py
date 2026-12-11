"""저장 캡처의 무료 평가·보고서·점수 전송 순서를 관리한다."""

import argparse
from datetime import datetime, timezone
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path

ROOT = None  # 명시적인 소스 검증에서만 checkout 경로를 지정한다.

from govbiz_evaluation_contracts.artifact_files import RUN_COMPARISON_FORMAT, comparison_bytes
from filelock import FileLock
from prefect import flow
from prefect.runtime import flow_run

from support_program_evidence.reports.reporting import EVALUATOR_VERSION, validate_judge_resume, validate_reassessment, write_json
from pipelines.flows.support_program_evidence.tasks import prepare, publish, render


@flow(name="govbiz-evidence-capture-evaluation", retries=0, timeout_seconds=300, persist_result=False)
def evaluate_capture(fixture, capture, reference, output_dir, case_ids: list[str] | None = None,
                     execution_spec_sha256: str | None = None, reassessment: dict | None = None,
                     judge_resume: dict | None = None) -> dict:
    reassessment = validate_reassessment(reassessment)
    judge_resume = validate_judge_resume(judge_resume)
    if reassessment is not None and judge_resume is not None:
        raise ValueError("conflicting evaluation provenance")
    memory = hasattr(output_dir, "files")
    if memory:
        lock = nullcontext()
    else:
        lock_dir = Path(os.environ.get("LLMOPS_WORK_DIR", (ROOT or Path.cwd()) / "work/llmops"))
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(lock_dir / "evaluation.lock"), timeout=0)
    with lock:
        output = output_dir if memory else Path(output_dir)
        output.mkdir(parents=True, exist_ok=False)
        manifest = {"status": "running", "prefect_flow_run_id": str(flow_run.id),
                    "started_at": datetime.now(timezone.utc).isoformat(), "model_api_calls": 0,
                    "report_format": RUN_COMPARISON_FORMAT}
        if execution_spec_sha256:
            manifest["execution_spec_sha256"] = execution_spec_sha256
        if judge_resume is not None:
            manifest["judge_resume"] = judge_resume
        write_json(output / "manifest.json", manifest)
        try:
            prepare_results = getattr(prepare, "fn", prepare) if memory else prepare
            render_results = getattr(render, "fn", render) if memory else render
            publish_results = getattr(publish, "fn", publish) if memory else publish
            current = prepare_results(fixture, capture, case_ids)
            baseline = prepare_results(fixture, reference, case_ids)
            if judge_resume is not None:
                current = {**current, "judge_resume": judge_resume}
            if reassessment is not None:
                current = {**current, "reassessment": reassessment,
                           "run_id": sha256(f"stored-response-reassessment:{reassessment['source_run_id']}:{reassessment['target_evaluator_version']}:{current['run_id']}".encode()).hexdigest()[:32]}
            manifest.update(evaluation_run_id=current["run_id"], reference_run_id=baseline["run_id"],
                            scope=current["summary"]["scope"],
                            capture_sha256=current["capture_sha256"], reference_capture_sha256=baseline["capture_sha256"],
                            fixture_sha256=current["fixture_sha256"], evaluator_version=EVALUATOR_VERSION)
            # 보고서 단계와 검증된 입력을 기록한다.
            manifest["stage"] = "report"
            write_json(output / "manifest.json", manifest)
            if memory:
                (output / "results.json").write_text(current["frame"].to_json(orient="records", force_ascii=False, indent=2))
            else:
                current["frame"].to_json(output / "results.json", orient="records", force_ascii=False, indent=2)
            report = render_results(current, baseline, "" if memory else str(output))
            if judge_resume is not None:
                report["judge_resume"] = judge_resume
            comparison_sha256 = sha256(comparison_bytes(report)).hexdigest()
            manifest["stage"] = "publish"
            write_json(output / "manifest.json", manifest)
            score_ids = publish_results(current)
            manifest.update(status="completed", score_ids=score_ids, comparison_sha256=comparison_sha256,
                            artifact_sha256=report["artifact_sha256"])
            if not current["summary"]["completed"] or not baseline["summary"]["completed"]:
                raise RuntimeError("Source evaluation is incomplete; partial results were preserved")
            manifest["stage"] = "completed"
        except BaseException:
            manifest["status"] = "failed"
            raise
        finally:
            manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
            write_json(output / "manifest.json", manifest)
        return {**manifest, "comparison": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if not os.environ.get("PREFECT_API_URL"):
        parser.error("PREFECT_API_URL is required; start the local evaluation server first")
    result = evaluate_capture(*(str(path.resolve()) for path in [args.fixture, args.capture, args.reference, args.output_dir]))
    print(json.dumps(result, ensure_ascii=False, indent=2))



if __name__ == "__main__":
    main()
