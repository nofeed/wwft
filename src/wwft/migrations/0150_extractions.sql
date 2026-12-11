CREATE TABLE extractions (
    job_id INTEGER PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    content_hash TEXT NOT NULL,
    extraction TEXT NOT NULL,
    extracted_at TEXT NOT NULL
);
