-- 기존 사유는 보존하고 호출·응답별로 실제 판정한 엔진을 제한한다.
ALTER TABLE ai_security_event
    DROP CHECK chk_ai_security_reason_v3,
    ADD CONSTRAINT chk_ai_security_reason_v4 CHECK (
        reason IN ('INSTRUCTION', 'CREDENTIAL', 'PERSONAL', 'POLICY')
        OR (event_type = 'BLOCK' AND stage = 'TOOL_CALL' AND engine = 'NEMO'
            AND reason IN ('TOOL_NOT_ALLOWED', 'INVALID_ARGS', 'INTENT_MISMATCH'))
        OR (event_type = 'BLOCK' AND stage = 'TOOL_CALL' AND engine = 'GOVBIZ'
            AND reason IN ('MISSING_CALL_ID', 'DUPLICATE_CALL'))
        OR (event_type = 'BLOCK' AND stage = 'TOOL' AND engine = 'NEMO'
            AND reason IN ('RESULT_ID_ERROR', 'DUPLICATE_RESULT', 'NAME_MISMATCH'))
    );
