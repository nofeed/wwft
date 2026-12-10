-- Lane C: application tracking, refusals and the learning log. Black and white lists are settings.
CREATE TABLE applications (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES jobs (id),
    company TEXT,
    title TEXT NOT NULL,
    via TEXT,
    applied_at TEXT,
    channel TEXT,
    contact TEXT,
    resume_label TEXT,
    notes TEXT,
    next_action_at TEXT,
    current_status TEXT NOT NULL
);
CREATE INDEX applications_job ON applications (job_id);

CREATE TABLE application_events (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications (id),
    status TEXT NOT NULL,
    date TEXT NOT NULL,
    note TEXT,
    source TEXT NOT NULL
);

CREATE TABLE feedback (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    signal TEXT NOT NULL,
    reasons TEXT NOT NULL,
    text TEXT,
    created_at TEXT NOT NULL
);

-- Its status is proposed or active; reverted is read from the undone flag of its change.
CREATE TABLE learned_rules (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    evidence TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'active')),
    change_id INTEGER REFERENCES preference_changes (id),
    created_at TEXT NOT NULL
);

CREATE TABLE preferences_new (
    field TEXT PRIMARY KEY,
    value TEXT,
    source TEXT NOT NULL CHECK (source IN ('resume', 'user', 'unknown', 'migration', 'prefill', 'undo', 'learned')),
    evidence TEXT,
    updated_at TEXT NOT NULL
);
INSERT INTO preferences_new SELECT field, value, source, evidence, updated_at FROM preferences;
DROP TABLE preferences;
ALTER TABLE preferences_new RENAME TO preferences;
