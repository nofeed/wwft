-- Only a date the source states as posted stays posted_at: Greenhouse first_published, Workable published_on.
ALTER TABLE jobs ADD COLUMN updated_at TEXT;
UPDATE job_sources SET posted_at = substr(nullif(json_extract(raw, '$.first_published'), ''), 1, 10)
WHERE source = 'greenhouse';
UPDATE job_sources SET posted_at = substr(nullif(json_extract(raw, '$.published_on'), ''), 1, 10)
WHERE source = 'workable';
UPDATE jobs SET
    posted_at = (SELECT min(posted_at) FROM job_sources WHERE job_id = jobs.id),
    updated_at = (
        SELECT max(substr(nullif(json_extract(raw, '$.updated_at'), ''), 1, 10)) FROM job_sources
        WHERE job_id = jobs.id AND source = 'greenhouse'
    )
WHERE id IN (SELECT job_id FROM job_sources WHERE source IN ('greenhouse', 'workable'));
