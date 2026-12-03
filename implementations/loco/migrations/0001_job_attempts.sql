CREATE TABLE public.loco_job_attempts (
    job_key text PRIMARY KEY,
    starts integer NOT NULL CHECK (starts BETWEEN 1 AND 3)
);
