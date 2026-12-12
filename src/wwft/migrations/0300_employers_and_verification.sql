-- Lane E. Who is behind a job, as you set it with set_company: for that job, and for every job posted
-- under the same name (alias_key, empty for an agency's post, which names only the agency).
CREATE TABLE employer_corrections (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    alias_key TEXT NOT NULL,
    company TEXT NOT NULL,
    confidence TEXT NOT NULL CHECK (confidence IN ('confirmed', 'likely')),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX employer_corrections_job ON employer_corrections (job_id);
CREATE INDEX employer_corrections_alias ON employer_corrections (alias_key);

-- The latest verification of each job: category, how, and each step as message codes and values.
CREATE TABLE verifications (
    job_id INTEGER PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    method TEXT NOT NULL,
    explanation TEXT NOT NULL,
    checked_at TEXT NOT NULL
);
