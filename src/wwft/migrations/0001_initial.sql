CREATE TABLE resumes (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('pdf', 'docx', 'markdown', 'text', 'html')),
    stored_file TEXT,
    text TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    imported_at TEXT NOT NULL
);

CREATE TABLE preferences (
    field TEXT PRIMARY KEY,
    value TEXT,
    source TEXT NOT NULL CHECK (source IN ('resume', 'user', 'unknown')),
    evidence TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE preference_changes (
    id INTEGER PRIMARY KEY,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    source TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
