CREATE TABLE ingestion_jobs (
    id text PRIMARY KEY,
    repository_id text NOT NULL,
    commit_sha text NOT NULL,
    owner uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('indexing', 'failed', 'completed')),
    total_chunks integer NOT NULL,
    processed_chunks integer NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE staged_chunks (
    LIKE code_chunks INCLUDING DEFAULTS,
    job_id text NOT NULL REFERENCES ingestion_jobs(id) ON DELETE CASCADE,
    PRIMARY KEY (job_id, id)
);
