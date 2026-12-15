"""평가 상태 변경 알림을 받으면 Ops에 이미 연결된 실행의 최신 상태를 확인한다."""

from uuid import UUID

from django.conf import settings
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from govbiz_evaluation_contracts.execution_webhook import notification_token
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .execution_contract import STATUS_UNAVAILABLE
from .models import EvaluationRun
from .services import PENDING_SYNC, sync_run


@never_cache
@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def notify(request):
    key = settings.LLMOPS_BUDGET_TOKEN
    if (
        not settings.LLMOPS_EXECUTION_WEBHOOK_ENABLED
        or len(key) < 32
        or not constant_time_compare(
            request.headers.get("Authorization", ""), "Bearer " + notification_token(key)
        )
    ):
        return Response(status=403)
    if not isinstance(request.data, dict) or set(request.data) != {"execution_id"}:
        return Response(status=400)
    try:
        execution_id = UUID(str(request.data["execution_id"]))
    except ValueError:
        return Response(status=400)

    # 미승인 회차·이미 종료된 실행의 알림은 무시한다. 알림 자체로 실행을 생성하지 않는다.
    run = EvaluationRun.objects.filter(
        **EvaluationRun.execution_link(execution_id), status__in=PENDING_SYNC
    ).first()
    if run is not None and sync_run(run).error_code == STATUS_UNAVAILABLE:
        return Response(status=503)
    return Response(status=204)
