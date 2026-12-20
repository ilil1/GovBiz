-- 기존 POLICY 이력은 유지한다. 새 세부 사유는 NeMo의 도구 실행 전 차단에만 사용한다.
ALTER TABLE ai_security_event
    DROP CHECK chk_ai_security_reason_v2,
    ADD CONSTRAINT chk_ai_security_reason_v3 CHECK (
        reason IN ('INSTRUCTION', 'CREDENTIAL', 'PERSONAL', 'POLICY')
        OR (reason IN ('TOOL_NOT_ALLOWED', 'INVALID_ARGS')
            AND stage = 'TOOL_CALL' AND engine = 'NEMO' AND event_type = 'BLOCK')
    );
