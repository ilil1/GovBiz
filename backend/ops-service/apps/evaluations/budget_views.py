"""실행기 전용 예산 경계. 관리자 쿠키로 호출할 수 없으며 별도 비밀값을 요구한다."""

from django.conf import settings
from django.utils.crypto import constant_time_compare
from govbiz_evaluation_contracts.model_operations import JUDGE_STAGES, MAX_INPUT_TOKENS
from rest_framework import serializers
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .budget import BudgetUnavailable, worker_action

CASE_ID = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}"
OPERATION_IDS = [
    r"material:[0-9]{1,2}:(?:generate|verify)",
    rf"answer:{CASE_ID}",
    rf"pair:{CASE_ID}:(?:ab|ba)",
    *(rf"{kind}:{CASE_ID}:(?:{'|'.join(stages)})" for kind, stages in JUDGE_STAGES),
]


class BudgetRequest(serializers.Serializer):
    worker_id = serializers.UUIDField()
    flow_id = serializers.UUIDField()
    spec_hash = serializers.RegexField(r"^[a-f0-9]{64}$")
    sequence = serializers.IntegerField(min_value=0, max_value=511, required=False)
    usage = serializers.JSONField(required=False, allow_null=True)
    input_token_count = serializers.IntegerField(
        min_value=0, max_value=MAX_INPUT_TOKENS, required=False
    )
    model = serializers.CharField(max_length=100, required=False)
    max_output_tokens = serializers.IntegerField(min_value=0, required=False)
    operation_id = serializers.RegexField(
        r"^(?:" + "|".join(OPERATION_IDS) + r")\Z",
        max_length=128,
        required=False,
        trim_whitespace=False,
    )

    def validate_input_token_count(self, value):
        if type(self.initial_data["input_token_count"]) is not int:
            raise serializers.ValidationError("정수 토큰 수가 필요합니다.")
        return value

    def validate(self, attrs):
        if "input_sha256" in self.initial_data or "dimensions" in self.initial_data:
            raise serializers.ValidationError("임베딩 호출은 신규 승인할 수 없습니다.")
        return attrs


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def api_budget(request, run_id, action):
    token = settings.LLMOPS_BUDGET_TOKEN
    if len(token) < 32 or not constant_time_compare(
        request.headers.get("Authorization", ""), "Bearer " + token
    ):
        return Response({"code": "BUDGET_AUTH_REQUIRED"}, status=403)
    if action not in {"claim", "authorize", "settle", "close"}:
        return Response({"code": "INVALID_BUDGET_ACTION"}, status=400)
    serializer = BudgetRequest(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        worker_action(run_id, action=action, **serializer.validated_data)
    except BudgetUnavailable:
        return Response({"code": "LIVE_BUDGET_UNAVAILABLE"}, status=409)
    return Response({"accepted": True})
