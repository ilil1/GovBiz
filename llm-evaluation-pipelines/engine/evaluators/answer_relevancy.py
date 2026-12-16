"""질문과 답변의 관련성을 승인된 OpenAI 호출로만 DeepEval에서 판정한다."""

from govbiz_evaluation_contracts.model_operations import DEEPEVAL_VERSION as VERSION
from support_program_evidence.evaluators import deepeval_judge
from support_program_evidence.evaluators.deepeval_judge import judge_fingerprint

__all__ = ["VERSION", "judge_settings", "judge_fingerprint", "evaluate_answer_relevancy"]


def judge_settings(model):
    return deepeval_judge.judge_settings(model, "answer_relevancy")


def _measure(judge, request, answer):
    from deepeval.metrics import AnswerRelevancyMetric
    from deepeval.test_case import LLMTestCase

    metric = AnswerRelevancyMetric(model=judge, include_reason=False, async_mode=False, eval_mode="llm")
    metric.measure(LLMTestCase(input=request.question, actual_output=answer), _show_indicator=False)
    return metric, metric.statements


def evaluate_answer_relevancy(prepared, capture, output_dir, budget, model, *, client=None):
    return deepeval_judge.run_judge(
        prepared,
        capture,
        output_dir,
        budget,
        judge_settings(model),
        client,
        field="answerRelevancy",
        measure=_measure,
    )
