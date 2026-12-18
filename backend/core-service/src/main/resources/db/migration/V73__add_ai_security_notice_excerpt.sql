-- 탐지한 공고 구간은 같은 요청의 다른 차단·탐지 이력으로 복사하지 않는다.
ALTER TABLE ai_security_event
    ADD COLUMN notice_excerpt VARCHAR(800) NULL,
    ADD CONSTRAINT chk_ai_security_notice_excerpt CHECK (
        notice_excerpt IS NULL OR (
            event_type = 'DETECTION' AND engine = 'CHEEZONE' AND stage = 'DOCUMENT'
            AND feature IN ('EVIDENCE', 'SEARCH', 'ASSISTANT') AND answer_state IS NOT NULL
        )
    );
