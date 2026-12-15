"""평가 실행기가 등록하고 Ops가 수신하는 상태 알림 계약."""

import hmac

PATH = "/internal/llmops/evaluations/status"


def notification_token(shared_key: str) -> str:
    """Prefect에는 예산 API에 사용할 수 없는 알림 전용 값만 저장한다."""
    if len(shared_key) < 32:
        raise ValueError("평가 실행기와 Ops의 공유 키가 설정되지 않았습니다.")
    return hmac.digest(shared_key.encode(), b"govbiz:execution-status-webhook:v1", "sha256").hex()
