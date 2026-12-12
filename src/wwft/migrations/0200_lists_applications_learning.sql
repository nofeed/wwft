-- Lane C: black and white lists, application tracking, refusals and the learning log.
-- layer: global, profile:<name> or search:<name>; a search uses every layer it runs under.
-- learned_id: the learning item that added the entry and reverts it.
CREATE TABLE list_entries (
    id INTEGER PRIMARY KEY,
    layer TEXT NOT NULL,
    list TEXT NOT NULL CHECK (list IN ('blacklist', 'whitelist')),
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    reason TEXT,
    added_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('user', 'learned', 'migration')),
    learned_id INTEGER REFERENCES learned_rules (id)
);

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

-- An applied item is active while its change is live: its setting still holds the learned value, or it
-- still owns a list entry; otherwise it shows as reverted.
CREATE TABLE learned_rules (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    evidence TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'applied')),
    created_at TEXT NOT NULL
);
