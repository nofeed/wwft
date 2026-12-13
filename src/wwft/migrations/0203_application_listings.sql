-- T2: the (source, source_id) keys of an application's job, so a listing that later moves to another job
-- (its city changed) is still already applied.
ALTER TABLE applications ADD COLUMN listings TEXT;
UPDATE applications
SET listings = (
    SELECT json_group_array(json_array(source, source_id)) FROM job_sources
    WHERE job_sources.job_id = applications.job_id
)
WHERE job_id IS NOT NULL;
