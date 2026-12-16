"""고정 근거와 답변을 승인된 OpenAI 호출로만 DeepEval에서 판정한다."""

from govbiz_evaluation_contracts.model_operations import DEEPEVAL_VERSION as VERSION
from support_program_evidence.evaluators import deepeval_judge
from support_program_evidence.evaluators.deepeval_judge import judge_fingerprint

__all__ = ["VERSION", "judge_settings", "judge_fingerprint", "evaluate_faithfulness"]


def judge_settings(model):
    settings = deepeval_judge.judge_settings(model, "faithfulness")
    settings["penalize_ambiguous_claims"] = True
    return settings


def _measure(judge, request, answer):
    from deepeval.metrics import FaithfulnessMetric
    from deepeval.test_case import LLMTestCase

    metric = FaithfulnessMetric(
        model=judge, include_reason=False, async_mode=False, eval_mode="llm", penalize_ambiguous_claims=True
    )
    metric.measure(
        LLMTestCase(
            input=request.question,
            actual_output=answer,
            retrieval_context=[chunk.text for chunk in request.chunks],
        ),
        _show_indicator=False,
    )
    return metric, metric.claims


def evaluate_faithfulness(prepared, capture, output_dir, budget, model, *, client=None):
    return deepeval_judge.run_judge(
        prepared,
        capture,
        output_dir,
        budget,
        judge_settings(model),
        client,
        field="faithfulness",
        measure=_measure,
    )
