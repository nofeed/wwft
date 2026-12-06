-- A listing from the employer's own board (an ATS) comes first when a job's fields are recomputed.
ALTER TABLE job_sources ADD COLUMN ats INTEGER NOT NULL DEFAULT 0;
-- Listings saved before each kept its own values take the values their job showed.
UPDATE job_sources SET fields = (
    SELECT json_object(
        'location', location, 'country', country, 'remote', remote, 'hiring_region', hiring_region,
        'salary_min', salary_min, 'salary_max', salary_max, 'currency', currency,
        'employment_type', employment_type, 'remote_evidence', json(remote_evidence)
    )
    FROM jobs WHERE jobs.id = job_sources.job_id
) WHERE fields IS NULL;
