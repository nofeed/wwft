CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    company TEXT,
    location TEXT,
    country TEXT,
    remote TEXT NOT NULL,
    hiring_region TEXT,
    salary_min REAL,
    salary_max REAL,
    currency TEXT,
    employment_type TEXT,
    posted_at TEXT,
    description TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE job_sources (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    url TEXT NOT NULL,
    posted_at TEXT,
    raw TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE (source, source_id)
);
CREATE INDEX job_sources_job ON job_sources (job_id);
CREATE INDEX job_sources_seen ON job_sources (source, scope, last_seen_at);

CREATE TABLE source_fetches (
    source TEXT NOT NULL,
    scope TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (source, scope)
);

CREATE VIRTUAL TABLE jobs_fts USING fts5 (title, company, description, content = 'jobs', content_rowid = 'id');
CREATE TRIGGER jobs_fts_insert AFTER INSERT ON jobs BEGIN
    INSERT INTO jobs_fts (rowid, title, company, description) VALUES (new.id, new.title, new.company, new.description);
END;
CREATE TRIGGER jobs_fts_update AFTER UPDATE ON jobs BEGIN
    INSERT INTO jobs_fts (jobs_fts, rowid, title, company, description)
        VALUES ('delete', old.id, old.title, old.company, old.description);
    INSERT INTO jobs_fts (rowid, title, company, description) VALUES (new.id, new.title, new.company, new.description);
END;
