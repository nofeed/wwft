CREATE TABLE job_vectors (
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    model TEXT NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY (job_id, model)
);
