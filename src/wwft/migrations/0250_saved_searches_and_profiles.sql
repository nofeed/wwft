CREATE TABLE profiles (
    name TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE saved_searches (
    name TEXT PRIMARY KEY,
    filters TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE search_runs (
    id INTEGER PRIMARY KEY,
    search TEXT NOT NULL REFERENCES saved_searches (name) ON DELETE CASCADE,
    ran_at TEXT NOT NULL,
    job_ids TEXT NOT NULL
);
