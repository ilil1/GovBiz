-- 기존 이력은 발췌 없음으로 유지한다. 통계와 판정 기록의 수명은 바꾸지 않는다.
ALTER TABLE ai_security_event
    ADD COLUMN question_excerpt VARCHAR(240) NULL,
    ADD COLUMN answer_excerpt VARCHAR(480) NULL,
    ADD COLUMN answer_state VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NULL,
    ADD CONSTRAINT chk_ai_security_answer_state CHECK (
        (answer_state IS NULL AND question_excerpt IS NULL AND answer_excerpt IS NULL)
        OR (answer_state IS NOT NULL AND (
            (answer_state = 'GENERATED' AND answer_excerpt IS NOT NULL)
            OR answer_state = 'BLOCKED'
            OR (answer_state IN ('NOT_GENERATED', 'UNAVAILABLE') AND answer_excerpt IS NULL)
        ))
    );
