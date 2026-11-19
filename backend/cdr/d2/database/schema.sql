
CREATE TABLE IF NOT EXISTS cases (
    case_id VARCHAR(100) PRIMARY KEY,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS cdr_imports (
    case_id VARCHAR(100) NOT NULL,
    import_id VARCHAR(100) NOT NULL,
    source_file VARCHAR(255),
    operator_name VARCHAR(150),
    imported_at TIMESTAMPTZ DEFAULT NOW(),

    PRIMARY KEY (case_id, import_id),

    FOREIGN KEY (case_id)
        REFERENCES cases(case_id)
);

CREATE TABLE IF NOT EXISTS cdr_records (
    case_id VARCHAR(100) NOT NULL,
    import_id VARCHAR(100) NOT NULL,
    record_id VARCHAR(100) NOT NULL,

    a_party VARCHAR(30) NOT NULL,
    b_party VARCHAR(30) NOT NULL,

    event_timestamp TIMESTAMPTZ NOT NULL,
    duration_seconds INTEGER,
    call_type VARCHAR(30),

    imei VARCHAR(40),
    imsi VARCHAR(40),

    tower_id VARCHAR(100),
    lac VARCHAR(50),

    operator_name VARCHAR(150),
    network_type VARCHAR(30),
    source_file VARCHAR(255),

    created_at TIMESTAMPTZ DEFAULT NOW(),

    PRIMARY KEY (case_id, record_id),

    FOREIGN KEY (case_id, import_id)
        REFERENCES cdr_imports(case_id, import_id),

    CHECK (duration_seconds IS NULL OR duration_seconds >= 0)
);

CREATE INDEX IF NOT EXISTS idx_cdr_a_party
ON cdr_records(a_party);

CREATE INDEX IF NOT EXISTS idx_cdr_b_party
ON cdr_records(b_party);

CREATE INDEX IF NOT EXISTS idx_cdr_imei
ON cdr_records(imei);

CREATE INDEX IF NOT EXISTS idx_cdr_imsi
ON cdr_records(imsi);

CREATE INDEX IF NOT EXISTS idx_cdr_timestamp
ON cdr_records(event_timestamp);

CREATE INDEX IF NOT EXISTS idx_cdr_tower
ON cdr_records(tower_id);

CREATE INDEX IF NOT EXISTS idx_cdr_case_timestamp
ON cdr_records(case_id, event_timestamp);
