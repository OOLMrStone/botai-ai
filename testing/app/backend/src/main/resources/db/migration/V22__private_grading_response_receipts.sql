-- Private diagnostics only: never selected by cabinet/public result queries.
-- Store bytea, not jsonb/text normalization, so invalid JSON and whitespace survive.
CREATE TABLE grading_response_receipts (
    run_id uuid NOT NULL,
    submission_id uuid NOT NULL REFERENCES grading_submissions(id) ON DELETE CASCADE,
    http_status integer NOT NULL CHECK (http_status BETWEEN 100 AND 599),
    response_body bytea NOT NULL CHECK (octet_length(response_body) <= 1048576),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '30 minutes',
    PRIMARY KEY (run_id, submission_id),
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 minutes')
);
CREATE INDEX grading_response_receipts_expiry_idx ON grading_response_receipts(expires_at);
