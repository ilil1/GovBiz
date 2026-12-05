"""기존 Core 관리자 인증과 CSRF를 재사용하는 평가 자료 관리 API."""

from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .catalog import DATASETS
from .dataset_management import DatasetConflict, change_dataset, dataset_data
from .dataset_regression import CandidateNotFound, candidate_page, import_candidate
from .models import EvaluationDataset


class DatasetWriteSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    expected_version = serializers.IntegerField(min_value=0, max_value=2**31 - 2)
    content = serializers.JSONField(required=False)
    archived = serializers.BooleanField(required=False)


def _write(request, action, dataset_id=None):
    data = DatasetWriteSerializer(data=request.data)
    allowed = {"request_id", "expected_version"}
    if action in {"CREATE", "UPDATE"}:
        allowed.add("content")
    if action == "ARCHIVE":
        allowed.add("archived")
    if (
        not isinstance(request.data, dict)
        or set(request.data) != allowed
        or type(request.data.get("expected_version")) is not int
        or (action in {"CREATE", "UPDATE"} and not isinstance(request.data.get("content"), dict))
        or (action == "ARCHIVE" and type(request.data.get("archived")) is not bool)
        or not data.is_valid()
    ):
        return Response(
            {
                "code": "DATASET_VALIDATION_ERROR",
                "detail": "평가 자료 요청의 항목·요청 ID·버전 형식을 확인하세요.",
            },
            status=400,
        )
    try:
        result = change_dataset(
            user=request.user, action=action, dataset_id=dataset_id, **data.validated_data
        )
    except EvaluationDataset.DoesNotExist:
        return Response(
            {"code": "DATASET_NOT_FOUND", "detail": "평가 자료를 찾을 수 없습니다."}, status=404
        )
    except DatasetConflict:
        return Response(
            {
                "code": "DATASET_CONFLICT",
                "detail": (
                    "자료 또는 요청 내용이 변경됐습니다. 최신 자료를 확인한 뒤 다시 저장하세요."
                ),
            },
            status=409,
        )
    except ValueError as error:
        return Response({"code": "DATASET_VALIDATION_ERROR", "detail": str(error)}, status=400)
    return Response(result, status=201 if action == "CREATE" else 200)


@never_cache
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def api_datasets(request):
    if request.method == "POST":
        return _write(request, "CREATE")
    return Response(
        {
            "datasets": [
                dataset_data(dataset)
                for dataset in EvaluationDataset.objects.prefetch_related("revisions")
            ],
            "builtin_count": len(DATASETS),
        }
    )


@never_cache
@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated])
def api_dataset(request, dataset_id):
    if request.method == "PUT":
        return _write(request, "UPDATE", dataset_id)
    return Response(dataset_data(get_object_or_404(EvaluationDataset, pk=dataset_id)))


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_dataset_publish(request, dataset_id):
    return _write(request, "PUBLISH", dataset_id)


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_dataset_archive(request, dataset_id):
    return _write(request, "ARCHIVE", dataset_id)


@never_cache
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_regression_candidates(request):
    try:
        if set(request.query_params) - {"page"} or any(
            len(request.query_params.getlist(key)) != 1 for key in request.query_params
        ):
            raise ValueError("조회 조건을 확인하세요.")
        page = int(request.query_params.get("page", "1"))
        return Response(candidate_page(page))
    except (TypeError, ValueError):
        return Response(
            {"code": "DATASET_VALIDATION_ERROR", "detail": "페이지 번호를 확인하세요."}, status=400
        )


class CandidateImportSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    reference_answer = serializers.CharField(required=False, max_length=1200, trim_whitespace=False)


@never_cache
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_regression_candidate_import(request, candidate_id):
    serializer = CandidateImportSerializer(data=request.data)
    if (
        not isinstance(request.data, dict)
        or not {"request_id"} <= set(request.data) <= {"request_id", "reference_answer"}
        or (
            "reference_answer" in request.data
            and not isinstance(request.data["reference_answer"], str)
        )
        or not serializer.is_valid()
    ):
        return Response(
            {"code": "DATASET_VALIDATION_ERROR", "detail": "요청과 비교 답변을 확인하세요."},
            status=400,
        )
    try:
        result, created = import_candidate(candidate_id, request.user, **serializer.validated_data)
    except CandidateNotFound:
        return Response(
            {
                "code": "REGRESSION_CANDIDATE_NOT_FOUND",
                "detail": "회귀 후보를 찾을 수 없습니다. 보존 기간을 확인하세요.",
            },
            status=404,
        )
    except DatasetConflict:
        return Response(
            {
                "code": "DATASET_CONFLICT",
                "detail": "이미 사용한 요청입니다. 새로고침 후 다시 시도하세요.",
            },
            status=409,
        )
    except ValueError as error:
        return Response({"code": "DATASET_VALIDATION_ERROR", "detail": str(error)}, status=400)
    return Response(result, status=201 if created else 200)
