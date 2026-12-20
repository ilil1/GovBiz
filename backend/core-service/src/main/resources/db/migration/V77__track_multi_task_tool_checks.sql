-- 복합 질문의 검사 건수는 기존 전체 검사에도 포함된다. 과거 이력에는 작업을 추정해 넣지 않는다.
CREATE TABLE ai_security_task_metric (
    metric_date DATE NOT NULL,
    tool_task VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    check_count BIGINT NOT NULL,
    PRIMARY KEY (metric_date, tool_task),
    CONSTRAINT chk_ai_task_count CHECK (check_count > 0),
    CONSTRAINT chk_ai_task_name CHECK (tool_task IN ('SAVED_PROGRAMS', 'COMPANY_PROFILE', 'PARTNER_MATCH'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE ai_security_event
    ADD COLUMN tool_task VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD CONSTRAINT chk_ai_event_tool_task CHECK (
        tool_task IS NULL OR (feature = 'ASSISTANT' AND stage IN ('TOOL_CALL', 'TOOL')
            AND tool_task IN ('SAVED_PROGRAMS', 'COMPANY_PROFILE', 'PARTNER_MATCH'))
    );
