-- 기존 기록은 자체 규칙으로 남기고 새 엔진의 검사 수를 소급하지 않는다.
ALTER TABLE ai_security_metric
    ADD COLUMN nemo_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN presidio_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN masked_count BIGINT NOT NULL DEFAULT 0,
    ADD CONSTRAINT chk_ai_security_engine_counts CHECK (
        nemo_checks BETWEEN 0 AND check_count AND presidio_checks BETWEEN 0 AND check_count
        AND masked_count BETWEEN 0 AND presidio_checks
        AND (masked_count = 0 OR stage = 'TOOL')
    );

ALTER TABLE ai_security_event
    ADD COLUMN engine VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'GOVBIZ',
    DROP CHECK chk_ai_security_event_stage,
    DROP CHECK chk_ai_security_event_reason,
    ADD CONSTRAINT chk_ai_security_stage_v2 CHECK (stage IN ('INPUT', 'DOCUMENT', 'TOOL_CALL', 'TOOL', 'OUTPUT')),
    ADD CONSTRAINT chk_ai_security_reason_v2 CHECK (reason IN ('INSTRUCTION', 'CREDENTIAL', 'PERSONAL', 'POLICY')),
    ADD CONSTRAINT chk_ai_security_engine CHECK (engine IN ('GOVBIZ', 'NEMO', 'PRESIDIO'));
