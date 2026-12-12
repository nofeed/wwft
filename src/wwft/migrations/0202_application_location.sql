-- T2: an application's location, so already-applied matching can compare cities; job-linked ones take
-- their job's.
ALTER TABLE applications ADD COLUMN location TEXT;
UPDATE applications SET location = (SELECT location FROM jobs WHERE jobs.id = applications.job_id)
WHERE job_id IS NOT NULL;
