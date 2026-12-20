-- 같은 검사에서 여러 유형이 발견될 수 있다. 원문·탐지 위치는 보관하지 않는다.
ALTER TABLE ai_security_metric
    ADD COLUMN person_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN address_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN bank_account_checks BIGINT NOT NULL DEFAULT 0,
    DROP CHECK chk_ai_security_engine_counts,
    ADD CONSTRAINT chk_ai_security_engine_counts_v2 CHECK (
        nemo_checks BETWEEN 0 AND check_count AND presidio_checks BETWEEN 0 AND check_count
        AND masked_count BETWEEN 0 AND presidio_checks
        AND (masked_count = 0 OR stage IN ('INPUT', 'TOOL'))
        AND person_checks BETWEEN 0 AND presidio_checks
        AND address_checks BETWEEN 0 AND presidio_checks
        AND bank_account_checks BETWEEN 0 AND presidio_checks
    );
