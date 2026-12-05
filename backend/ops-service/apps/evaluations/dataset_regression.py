"""운영 회귀 후보를 독립된 평가 자료 초안으로 가져온다."""

from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction

from .dataset_management import DatasetConflict, change_dataset, dataset_data
from .models import (
    EvaluationDatasetChange,
    ProductionRegressionCandidate,
    RegressionCandidateImport,
)
from .production_quality import cutoff, digest, retained_samples


class CandidateNotFound(Exception):
    """보존 기간이 끝났거나 존재하지 않는 후보."""


def candidate_page(page):
    if page < 1 or page > 100000:
        raise ValueError("페이지 번호를 확인하세요.")
    candidates = list(
        ProductionRegressionCandidate.objects.filter(sample__in=retained_samples())
        .select_related("sample")
        .order_by("-created_at", "-id")[(page - 1) * 20 : page * 20 + 1]
    )
    imports = {
        item.candidate_id: str(item.dataset_id)
        for item in RegressionCandidateImport.objects.filter(
            candidate_id__in=[candidate.pk for candidate in candidates[:20]]
        )
    }
    results = []
    for candidate in candidates[:20]:
        snapshot = candidate.snapshot
        material = snapshot["material"]
        results.append(
            {
                "id": str(candidate.pk),
                "sample_id": str(candidate.sample_id),
                "captured_at": snapshot["captured_at"],
                "expires_at": (
                    candidate.sample.received_at
                    + timedelta(days=settings.LLMOPS_PRODUCTION_SAMPLE_RETENTION_DAYS)
                ).isoformat(),
                "source_document_id": snapshot["source_document_id"],
                "question": material["question"],
                "reference_answer": snapshot["reference_answer"],
                "expected_status": snapshot["expected_status"],
                "chunks": [
                    {"id": chunk["id"], "order": chunk["order"], "text": chunk["text"]}
                    for chunk in material["chunks"]
                ],
                "expected_citation_ids": snapshot["expected_citation_ids"],
                "imported_dataset_id": imports.get(candidate.pk),
            }
        )
    return {"results": results, "page": page, "has_next": len(candidates) > 20}


def candidate_content(snapshot, reference_answer=None):
    material = snapshot["material"]
    chunks = material["chunks"]
    citation_ids = snapshot["expected_citation_ids"]
    status = snapshot["expected_status"]
    chunk_ids = [chunk["id"] for chunk in chunks]
    if (
        len(set(chunk_ids)) != len(chunk_ids)
        or len(set(citation_ids)) != len(citation_ids)
        or not set(citation_ids) <= set(chunk_ids)
        or status not in {"ANSWERED", "INSUFFICIENT_EVIDENCE"}
        or bool(citation_ids) != (status == "ANSWERED")
    ):
        raise ValueError("회귀 후보의 답변 상태와 출처를 확인하세요.")
    orders = [index for index, chunk in enumerate(chunks) if chunk["id"] in citation_ids]
    answer = snapshot["reference_answer"] if reference_answer is None else reference_answer
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 1200:
        raise ValueError("비교 답변을 1,200자 이내로 수정해 주세요.")
    return {
        "title": f"운영 표본 회귀 평가 · {material['question'][:120]}",
        "description": (
            "운영 표본에서 검토한 답변을 바탕으로 작성했습니다. "
            "등록 전에 질문과 공고 내용의 개인정보 및 비교 답변을 확인해 주세요."
        ),
        "documents": [
            {
                "id": "doc-1",
                "title": "운영 표본 공고",
                "source_url": "",
                "chunks": [chunk["text"] for chunk in chunks],
            }
        ],
        "cases": [
            {
                "id": "Q01",
                "document_id": "doc-1",
                "question": material["question"],
                "expected_status": status,
                "expected_citation_orders": orders,
                "reference_facts": [],
                "forbidden_claims": [],
                "answer": {"text": answer, "status": status, "citation_orders": orders},
            }
        ],
    }


def import_candidate(candidate_id, user, request_id, reference_answer=None):
    stamp = digest({"candidate_id": str(candidate_id), "reference_answer": reference_answer})

    def previous(*, lock=False):
        changes = EvaluationDatasetChange.objects
        if lock:
            changes = changes.select_for_update()
        change = changes.filter(pk=request_id).first()
        if change is None:
            return None
        mappings = RegressionCandidateImport.objects
        if lock:
            mappings = mappings.select_for_update()
        mapping = mappings.filter(candidate_id=candidate_id, change=change).first()
        if mapping is None or mapping.request_sha256 != stamp or change.actor_id != user.pk:
            raise DatasetConflict
        return change.response

    try:
        with transaction.atomic():
            response = previous()
            if response is not None:
                return response, False
            existing = (
                RegressionCandidateImport.objects.select_related("dataset")
                .filter(pk=candidate_id)
                .first()
            )
            if existing:
                return dataset_data(existing.dataset), False
            candidate = ProductionRegressionCandidate.objects.filter(pk=candidate_id).first()
            if candidate is None:
                raise CandidateNotFound
            sample = retained_samples().select_for_update().filter(pk=candidate.sample_id).first()
            if sample is None or sample.received_at < cutoff():
                raise CandidateNotFound
            # 잠금 획득 후에는 REPEATABLE READ의 오래된 스냅샷이 아닌 현재 후보를 읽는다.
            candidate = (
                ProductionRegressionCandidate.objects.select_for_update()
                .filter(pk=candidate_id, sample=sample)
                .first()
            )
            if candidate is None:
                raise CandidateNotFound
            if candidate.imported_dataset_id:
                existing = (
                    RegressionCandidateImport.objects.select_for_update()
                    .select_related("dataset")
                    .get(pk=candidate_id)
                )
                response = previous(lock=True)
                if response is not None:
                    return response, False
                return dataset_data(existing.dataset), False
            content = candidate_content(candidate.snapshot, reference_answer)
            response = change_dataset(
                user=user,
                request_id=request_id,
                expected_version=0,
                action="CREATE",
                content=content,
            )
            RegressionCandidateImport.objects.create(
                candidate_id=candidate_id,
                dataset_id=response["id"],
                change_id=request_id,
                request_sha256=stamp,
            )
            candidate.imported_dataset_id = response["id"]
            candidate.save(update_fields=["imported_dataset"])
            return response, True
    except IntegrityError:
        # 서로 다른 후보의 같은 요청 ID가 동시에 INSERT된 경우 롤백 후 새 스냅샷에서 확인한다.
        response = previous()
        if response is not None:
            return response, False
        raise DatasetConflict from None
