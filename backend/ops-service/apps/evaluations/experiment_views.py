"""공고 가져오기와 비용 없는 미리보기를 유료 실행 승인과 분리한다."""

from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from govbiz_evaluation_contracts.execution_spec import digest
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .admission import AdmissionUnavailable
from .artifact_store import ResultsUnavailable
from .budget import BudgetUnavailable
from .catalog import allowed_models
from .dataset_management import DatasetConflict
from .experiment_materials import extract_source
from .experiments import experiment_data, plan_experiment, start_experiment
from .langfuse_prompts import PromptUnavailable
from .models import PromptExperiment
from .services import RequestConflict


class SourceSerializer(serializers.Serializer):
    source_code = serializers.ChoiceField(choices=("BIZINFO", "KSTARTUP"))
    source_id = serializers.RegexField(r"^[A-Za-z0-9_.-]{1,120}$")


class PlanSerializer(serializers.Serializer):
    sources = serializers.ListField(
        child=serializers.CharField(max_length=65536), min_length=1, max_length=15
    )
    model = serializers.CharField(max_length=120)
    judge_model = serializers.CharField(max_length=120)
    before = serializers.UUIDField(allow_null=True)
    after = serializers.UUIDField(allow_null=True)
    repeats = serializers.IntegerField(min_value=1, max_value=3)


class StartSerializer(PlanSerializer):
    request_id = serializers.UUIDField()
    plan_hash = serializers.RegexField(r"^[a-f0-9]{64}$")
    confirm_paid_run = serializers.BooleanField()


def _error(detail, status=400):
    return Response({"detail": detail}, status=status)


def _post(request, schema):
    serializer = schema(data=request.data)
    if (
        not isinstance(request.data, dict)
        or set(request.data) != set(serializer.fields)
        or not serializer.is_valid()
    ):
        return _error("공고·모델·프롬프트와 요청 형식을 확인하세요.")
    data = serializer.validated_data
    try:
        if schema is SourceSerializer:
            return Response(extract_source(request.user, data["source_code"], data["source_id"]))
        if schema is PlanSerializer:
            plan, _, _ = plan_experiment(request.user, data)
            return Response({**plan, "plan_hash": digest(plan)})
        if request.data["confirm_paid_run"] is not True:
            return _error("유료 호출에 명시적으로 동의해야 시작할 수 있습니다.")
        return Response(experiment_data(start_experiment(request.user, data)), status=201)
    except (RequestConflict, DatasetConflict):
        return _error("이전 요청이나 미리보기와 조건이 다릅니다. 다시 확인하세요.", 409)
    except BudgetUnavailable:
        return _error(
            "실험 전체 예산을 예약할 수 없습니다. 남은 호출 수와 토큰 한도를 확인하세요.", 409
        )
    except AdmissionUnavailable:
        return _error("평가 접수가 중지되었거나 접수 상태를 확인할 수 없습니다.", 503)
    except (ResultsUnavailable, PromptUnavailable):
        return _error("실행 버전이나 프롬프트를 확인할 수 없습니다.", 503)
    except ValueError as exc:
        return _error(str(exc))


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def source(request):
    return _post(request, SourceSerializer)


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def preview(request):
    return _post(request, PlanSerializer)


@never_cache
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def experiments(request):
    if request.method == "POST":
        return _post(request, StartSerializer)
    query = PromptExperiment.objects.filter(requested_by=request.user).order_by("-created_at")[:20]
    return Response(
        {
            "models": list(allowed_models()),
            "experiments": [
                {
                    "id": item.pk,
                    "created_at": item.created_at,
                    "prompts": [p["name"] for p in item.plan["prompts"]],
                }
                for item in query
            ],
        }
    )


@never_cache
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def detail(request, experiment_id):
    item = get_object_or_404(PromptExperiment, pk=experiment_id, requested_by=request.user)
    return Response(experiment_data(item))
