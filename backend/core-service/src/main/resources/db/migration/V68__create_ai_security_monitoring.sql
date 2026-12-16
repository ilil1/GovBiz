CREATE TABLE ai_security_metric (
    metric_date DATE NOT NULL,
    feature VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    stage VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    check_count BIGINT NOT NULL,
    last_received_at DATETIME(6) NOT NULL,
    PRIMARY KEY (metric_date, feature, stage),
    CONSTRAINT chk_ai_security_metric_count CHECK (check_count > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE ai_security_event (
    id BIGINT NOT NULL AUTO_INCREMENT,
    occurred_at DATETIME(6) NOT NULL,
    feature VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    stage VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    reason VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    trace_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    review_version INT NOT NULL DEFAULT 0,
    PRIMARY KEY (id),
    KEY idx_ai_security_time (occurred_at, id),
    KEY idx_ai_security_feature_time (feature, occurred_at, id),
    CONSTRAINT chk_ai_security_event_stage CHECK (stage IN ('INPUT', 'DOCUMENT', 'TOOL', 'OUTPUT')),
    CONSTRAINT chk_ai_security_event_reason CHECK (reason IN ('INSTRUCTION', 'CREDENTIAL', 'PERSONAL')),
    CONSTRAINT chk_ai_security_event_version CHECK (review_version >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE ai_security_review (
    event_id BIGINT NOT NULL,
    version INT NOT NULL,
    verdict VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    reviewer_id BIGINT NOT NULL,
    reviewed_at DATETIME(6) NOT NULL,
    PRIMARY KEY (event_id, version),
    CONSTRAINT fk_ai_security_review_event FOREIGN KEY (event_id) REFERENCES ai_security_event(id),
    CONSTRAINT chk_ai_security_review_version CHECK (version > 0),
    CONSTRAINT chk_ai_security_review_verdict CHECK (verdict IN ('CONFIRMED', 'FALSE_POSITIVE', 'DEFERRED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
