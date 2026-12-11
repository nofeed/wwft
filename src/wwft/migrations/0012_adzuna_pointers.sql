-- Adzuna rows are pointers: ad text stored before that (the API summary) is cleared.
UPDATE job_sources SET fields = json_set(fields, '$.description', '')
WHERE source = 'adzuna' AND fields IS NOT NULL;
DELETE FROM job_vectors WHERE job_id IN (
    SELECT job_id FROM job_sources GROUP BY job_id HAVING max(source <> 'adzuna') = 0
);
UPDATE jobs SET description = '' WHERE id IN (
    SELECT job_id FROM job_sources GROUP BY job_id HAVING max(source <> 'adzuna') = 0
);
