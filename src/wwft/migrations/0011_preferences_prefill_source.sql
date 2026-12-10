-- Skills taken from a stored resume by search are logged with their own source.
CREATE TABLE preferences_new (
    field TEXT PRIMARY KEY,
    value TEXT,
    source TEXT NOT NULL CHECK (source IN ('resume', 'user', 'unknown', 'migration', 'prefill', 'undo')),
    evidence TEXT,
    updated_at TEXT NOT NULL
);
INSERT INTO preferences_new SELECT field, value, source, evidence, updated_at FROM preferences;
DROP TABLE preferences;
ALTER TABLE preferences_new RENAME TO preferences;
