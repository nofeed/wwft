-- Lane F. Each search run (of a saved search, or of none), and every job it set aside as the result row it
-- would have shown, with all its reasons: list_filtered reads the latest run's.
CREATE TABLE filter_runs (
    id INTEGER PRIMARY KEY,
    search TEXT REFERENCES saved_searches (name) ON DELETE CASCADE,
    ran_at TEXT NOT NULL
);
CREATE INDEX filter_runs_search ON filter_runs (search);

CREATE TABLE filter_results (
    run INTEGER NOT NULL REFERENCES filter_runs (id) ON DELETE CASCADE,
    job_id INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    row TEXT NOT NULL,
    PRIMARY KEY (run, job_id)
);
