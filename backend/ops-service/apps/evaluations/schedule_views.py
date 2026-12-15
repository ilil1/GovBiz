"""기존 Core 관리자 세션과 CSRF로 승인하는 일별 평가 계획 API."""

from uuid import UUID

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import orchestration
from .admission import AdmissionUnavailable
from .artifact_store import ResultsUnavailable
from .budget import BudgetUnavailable
from .catalog import dataset_label, get_dataset
from .execution_contract import ExecutionUnavailable
from .models import EvaluationSchedule
from .schedule_settings import change_settings, enabled, status
from .schedules import (
    SEOUL,
    ScheduleBlocked,
    admit_scheduled_run,
    apply_schedules,
    create_schedule,
    pause_schedule,
)
from .services import BuiltinDatasetRetired, RequestConflict


@never_cache
@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def admit_schedule(request, schedule_id):
    token = settings.LLMOPS_BUDGET_TOKEN
    if len(token) < 32 or not constant_time_compare(
        request.headers.get("Authorization", ""), "Bearer " + token
    ):
        return Response({"code": "BUDGET_AUTH_REQUIRED"}, status=403)
    if not isinstance(request.data, dict) or set(request.data) != {"flow_id"}:
        return Response({"code": "INVALID_SCHEDULE_RUN"}, status=400)
    try:
        flow_id = UUID(str(request.data["flow_id"]))
        start = orchestration.schedules.scheduled_start(schedule_id, flow_id)
    except ExecutionUnavailable:
        return Response({"code": "PREFECT_UNAVAILABLE"}, status=503)
    except ValueError:
        return Response({"code": "INVALID_SCHEDULE_RUN"}, status=409)
    try:
        return Response(admit_scheduled_run(schedule_id, flow_id, start))
    except EvaluationSchedule.DoesNotExist:
        return Response({"code": "SCHEDULE_NOT_FOUND"}, status=404)


class ScheduleReasonSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    reason = serializers.CharField(max_length=500, allow_blank=False)

    def validate_reason(self, value):
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise serializers.ValidationError("사유는 제어 문자 없이 입력하세요.")
        return value


class ScheduleSerializer(ScheduleReasonSerializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    dataset_id = serializers.CharField(max_length=100)

    def validate_dataset_id(self, value):
        try:
            get_dataset(value)
        except KeyError:
            raise serializers.ValidationError("등록된 평가 자료를 선택하세요.") from None
        return value

    reference_capture_id = serializers.CharField(max_length=100)
    baseline_version = serializers.IntegerField(min_value=1, allow_null=True)
    execution_profile = serializers.RegexField(r"^[a-f0-9]{64}$")
    live_config = serializers.JSONField()
    confirm_paid_run = serializers.BooleanField()
    daily_at = serializers.TimeField(input_formats=["%H:%M"])
    starts_on = serializers.DateField()
    ends_on = serializers.DateField()

    def validate_reference_capture_id(self, value):
        if value.startswith("run:"):
            try:
                if str(UUID(value[4:])) != value[4:]:
                    raise ValueError
            except ValueError:
                raise serializers.ValidationError("비교 기준 식별자를 확인하세요.") from None
        return value

    def validate(self, attrs):
        is_reviewed = attrs["reference_capture_id"].startswith("run:")
        if is_reviewed != (attrs["baseline_version"] is not None):
            raise serializers.ValidationError("비교 답변과 기준 버전이 일치하지 않습니다.")
        return attrs


class ScheduleSettingsSerializer(ScheduleReasonSerializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    expected_revision = serializers.IntegerField(min_value=0, max_value=2**53 - 2)
    enabled = serializers.BooleanField()


def schedule_write_response(data, *, created=False):
    # 계획·정책 변경은 이미 커밋됐다. 같은 UUID를 다시 보내면 누락된 예약만 복구한다.
    try:
        apply_schedules()
    except ExecutionUnavailable:
        return Response(
            {
                "code": "PREFECT_SCHEDULE_UNCONFIRMED",
                "detail": (
                    "변경 내용은 Ops에 저장됐지만 Prefect 일정 반영을 확인하지 못했습니다. "
                    "잠시 후 같은 요청으로 다시 확인하세요."
                ),
            },
            status=503,
        )
    return Response(data, status=201 if created else 200)


@never_cache
@api_view(["GET", "POST"])
def api_schedule_settings(request):
    if request.method == "GET":
        return Response(status())
    data = ScheduleSettingsSerializer(data=request.data)
    if (
        not isinstance(request.data, dict)
        or set(request.data) - set(data.fields)
        or type(request.data.get("enabled")) is not bool
        or type(request.data.get("expected_revision")) is not int
        or ("reason" in request.data and not isinstance(request.data["reason"], str))
    ):
        raise serializers.ValidationError("정기 접수 설정의 허용된 항목과 형식을 확인하세요.")
    data.is_valid(raise_exception=True)
    try:
        result = change_settings(user=request.user, **data.validated_data)
    except RequestConflict:
        return Response(
            {
                "code": "SCHEDULE_SETTINGS_CONFLICT",
                "detail": "설정 또는 요청 내용이 변경됐습니다. 현재 상태를 다시 확인하세요.",
            },
            status=409,
        )
    return schedule_write_response(result)


def schedule_data(schedule):
    today = timezone.now().astimezone(SEOUL).date()
    return {
        "id": str(schedule.pk),
        "dataset_id": schedule.dataset_id,
        "dataset_label": dataset_label(schedule.dataset_id),
        "requested_by": schedule.requested_by.get_username(),
        "request": schedule.request,
        "max_usage": schedule.max_usage,
        "daily_at": schedule.daily_at.strftime("%H:%M"),
        "starts_on": schedule.starts_on.isoformat(),
        "ends_on": schedule.ends_on.isoformat(),
        "reason": schedule.reason,
        "created_at": schedule.created_at.isoformat(),
        "state": "paused"
        if schedule.paused_at
        else "expired"
        if today > schedule.ends_on
        else "active",
        "paused_at": schedule.paused_at.isoformat() if schedule.paused_at else None,
        "paused_by": schedule.paused_by.get_username() if schedule.paused_by_id else None,
        "pause_reason": schedule.pause_reason,
        "occurrences": [
            {
                "id": str(item.pk),
                "scheduled_on": item.scheduled_on.isoformat(),
                "status": item.status,
                "reason_code": item.reason_code,
                "run_id": str(item.run_id) if item.run_id else None,
                "run_status": item.run.status if item.run_id else None,
                "production_prompt_version": (
                    item.run.live_config.get("prompt", {}).get("version") if item.run_id else None
                ),
            }
            for item in schedule.occurrences.select_related("run").order_by("-scheduled_on")
        ],
    }


ERRORS = {
    "RAG_EVALUATION_RETIRED": "고정 원문의 근거 검색과 답변 평가는 더 이상 지원하지 않습니다.",
    "SCHEDULE_DISABLED": "정기 실행 또는 선택한 새 모델 평가가 비활성화되어 있습니다.",
    "SCHEDULE_BUDGET_UNAVAILABLE": "누적 평가 한도와 사용 내역을 확인하세요.",
    "EXECUTION_PROFILE_CHANGED": "실행 설정이 변경됐습니다. 화면을 새로고침하세요.",
    "CUSTOM_PROMPT_SCHEDULE_UNSUPPORTED": "정기 평가에는 서비스에 적용된 프롬프트를 사용합니다.",
    "REVIEWED_BASELINE_REQUIRED": "사람 검토와 품질 판정을 통과한 현재 비교 기준이 필요합니다.",
    "ACTIVE_SCHEDULE_EXISTS": "이 자료의 기존 계획을 중지한 뒤 새 계획을 등록하세요.",
}


@never_cache
@api_view(["GET", "POST"])
def api_schedules(request):
    if request.method == "GET":
        try:
            page = int(request.query_params.get("page", "1"))
            if page < 1:
                raise ValueError
        except ValueError:
            return Response({"detail": "페이지를 확인하세요."}, status=400)
        rows = EvaluationSchedule.objects.select_related("requested_by", "paused_by").order_by(
            "-created_at", "id"
        )
        return Response(
            {
                "enabled": enabled(),
                "timezone": "Asia/Seoul",
                "page": page,
                "total": rows.count(),
                "results": [schedule_data(row) for row in rows[(page - 1) * 25 : page * 25]],
            }
        )
    data = ScheduleSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    try:
        schedule, created = create_schedule(request.user, **data.validated_data)
    except BuiltinDatasetRetired:
        return Response({"code": "BUILTIN_DATASET_RETIRED"}, status=400)
    except ScheduleBlocked as error:
        return Response({"code": error.code, "detail": ERRORS[error.code]}, status=409)
    except RequestConflict:
        return Response({"code": "SCHEDULE_CONFLICT"}, status=409)
    except AdmissionUnavailable as error:
        return Response({"code": error.code}, status=503)
    except BudgetUnavailable:
        return Response({"code": "LIVE_BUDGET_UNAVAILABLE"}, status=400)
    except ResultsUnavailable:
        return Response({"code": "RESULTS_UNAVAILABLE"}, status=503)
    except (ValueError, TypeError, KeyError):
        return Response({"code": "INVALID_SCHEDULE"}, status=400)
    return schedule_write_response(schedule_data(schedule), created=created)


@never_cache
@api_view(["POST"])
def api_pause_schedule(request, schedule_id):
    get_object_or_404(EvaluationSchedule, pk=schedule_id)
    data = ScheduleReasonSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    try:
        schedule = pause_schedule(schedule_id, request.user, **data.validated_data)
    except RequestConflict:
        return Response({"code": "SCHEDULE_CONFLICT"}, status=409)
    return schedule_write_response(schedule_data(schedule))
