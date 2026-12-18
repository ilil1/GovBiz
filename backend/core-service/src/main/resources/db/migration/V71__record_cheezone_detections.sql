-- 기존 차단과 검토 기록은 유지한다. CheezOne 탐지는 같은 검사의 부가 관측이다.
ALTER TABLE ai_security_metric
    ADD COLUMN cheezone_checks BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN cheezone_ms BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN cheezone_incomplete BIGINT NOT NULL DEFAULT 0,
    DROP CHECK chk_ai_security_joint_checks,
    ADD CONSTRAINT chk_ai_security_cheezone CHECK (
        cheezone_checks BETWEEN 0 AND nemo_checks
        AND cheezone_incomplete BETWEEN 0 AND nemo_checks - cheezone_checks
        AND cheezone_ms >= 0 AND (cheezone_checks > 0 OR cheezone_ms = 0)
        AND (cheezone_checks + cheezone_incomplete = 0 OR stage IN ('INPUT', 'DOCUMENT', 'TOOL'))
    ),
    ADD CONSTRAINT chk_ai_security_joint_checks_v2 CHECK (
        joint_checks IS NULL OR (
            joint_checks BETWEEN cheezone_checks AND nemo_checks
            AND joint_checks - cheezone_checks <= presidio_checks
            AND nemo_checks - joint_checks <= check_count - presidio_checks
        )
    );

ALTER TABLE ai_security_event
    ADD COLUMN event_type VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'BLOCK',
    ADD COLUMN score_bps SMALLINT UNSIGNED NULL,
    DROP CHECK chk_ai_security_engine,
    ADD CONSTRAINT chk_ai_security_event_type CHECK (
        (event_type = 'BLOCK' AND engine IN ('GOVBIZ', 'NEMO', 'PRESIDIO') AND score_bps IS NULL)
        OR (event_type = 'DETECTION' AND engine = 'CHEEZONE' AND reason = 'INSTRUCTION'
            AND stage IN ('INPUT', 'DOCUMENT', 'TOOL') AND score_bps IS NOT NULL AND score_bps <= 10000)
    ),
    ADD KEY idx_ai_security_type_time (event_type, occurred_at, id);
