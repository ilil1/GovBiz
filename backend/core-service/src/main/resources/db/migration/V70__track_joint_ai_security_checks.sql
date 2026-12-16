ALTER TABLE ai_security_metric
    ADD COLUMN joint_checks BIGINT NULL,
    ADD CONSTRAINT chk_ai_security_joint_checks CHECK (
        joint_checks IS NULL OR (
            joint_checks BETWEEN 0 AND LEAST(nemo_checks, presidio_checks)
            AND nemo_checks - joint_checks <= check_count - presidio_checks
        )
    );

-- 기존 일별·기능별·단계별 집계에서 공동 참여 건수가 확정되는 행만 채운다.
-- 자체 규칙만 거친 검사도 있어 두 엔진 참여 수의 합에서 전체를 빼면 안 된다.
UPDATE ai_security_metric
SET joint_checks = LEAST(nemo_checks, presidio_checks)
WHERE nemo_checks IN (0, check_count) OR presidio_checks IN (0, check_count);
