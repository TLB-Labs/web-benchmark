CREATE TABLE IF NOT EXISTS apalis.job_starts (
    job_id text PRIMARY KEY REFERENCES apalis.jobs (id) ON DELETE CASCADE,
    starts integer NOT NULL CHECK (starts BETWEEN 1 AND 3)
);

GRANT USAGE ON SCHEMA apalis TO wb_entry;
GRANT SELECT, INSERT, UPDATE, DELETE ON apalis.jobs, apalis.workers, apalis.job_starts TO wb_entry;
