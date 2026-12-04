-- Every HTTP request and fetch attempt, failed ones included: rate limits hold across processes.
ALTER TABLE source_fetches RENAME TO source_fetches_old;
CREATE TABLE source_fetches (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    scope TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('request', 'fetch')),
    status TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX source_fetches_recent ON source_fetches (source, kind, at);
INSERT INTO source_fetches (source, scope, kind, status, at)
    SELECT source, scope, 'fetch', 'ok', fetched_at FROM source_fetches_old;
DROP TABLE source_fetches_old;

ALTER TABLE preference_changes ADD COLUMN reported INTEGER NOT NULL DEFAULT 0;
ALTER TABLE preference_changes ADD COLUMN undone INTEGER NOT NULL DEFAULT 0;
UPDATE preference_changes SET reported = 1;

CREATE TABLE preferences_new (
    field TEXT PRIMARY KEY,
    value TEXT,
    source TEXT NOT NULL CHECK (source IN ('resume', 'user', 'unknown', 'migration', 'undo')),
    evidence TEXT,
    updated_at TEXT NOT NULL
);
INSERT INTO preferences_new SELECT field, value, source, evidence, updated_at FROM preferences;
DROP TABLE preferences;
ALTER TABLE preferences_new RENAME TO preferences;

UPDATE preferences SET field = 'sources.enabled' WHERE field = 'enabled_sources';
UPDATE preferences SET field = 'sources.disabled' WHERE field = 'disabled_sources';
UPDATE preferences SET field = 'sources.rate_limits' WHERE field = 'rate_limits';
UPDATE preferences SET field = 'sources.companies' WHERE field = 'companies';
UPDATE preferences SET field = 'work_mode.phrases' WHERE field = 'work_mode_phrases';
UPDATE preferences SET field = 'ranking.embedding_model' WHERE field = 'embedding_model';

-- Every matched work-mode phrase, as a JSON list.
UPDATE jobs SET remote_evidence = json_array(remote_evidence) WHERE remote_evidence IS NOT NULL;
-- Fields two sources state differently, as a JSON list; each listing keeps its own values.
ALTER TABLE jobs ADD COLUMN disagree TEXT;
ALTER TABLE job_sources ADD COLUMN fields TEXT;

DROP TRIGGER jobs_fts_update;
CREATE TRIGGER jobs_fts_update AFTER UPDATE OF title, company, description ON jobs BEGIN
    INSERT INTO jobs_fts (jobs_fts, rowid, title, company, description)
        VALUES ('delete', old.id, old.title, old.company, old.description);
    INSERT INTO jobs_fts (rowid, title, company, description) VALUES (new.id, new.title, new.company, new.description);
END;

-- A search's full result list, so later pages read it instead of fetching again.
CREATE TABLE search_pages (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    body TEXT NOT NULL
);
