-- AI가 유형별로 보고한 검사 횟수만 누적한다. 기존 마스킹 합계에서 과거 유형을 추정하지 않는다.
ALTER TABLE ai_security_metric
    ADD COLUMN email_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN phone_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN resident_number_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN business_number_checks BIGINT NOT NULL DEFAULT 0,
    ADD CONSTRAINT chk_ai_security_identifier_counts CHECK (
        email_checks BETWEEN 0 AND presidio_checks
        AND phone_checks BETWEEN 0 AND presidio_checks
        AND resident_number_checks BETWEEN 0 AND presidio_checks
        AND business_number_checks BETWEEN 0 AND presidio_checks
    );
