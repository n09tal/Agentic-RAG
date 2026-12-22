-- One row per question that started a run, for the limits of the public page (backend/api/limits.py).
-- Only a hash of the visitor's address is kept, and rows are deleted after two days.
CREATE TABLE question_log (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    client_hash TEXT NOT NULL,
    asked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    model_calls INTEGER CHECK (model_calls >= 0)  -- NULL until the run reports how many it made
);

CREATE INDEX question_log_client_idx ON question_log (client_hash, asked_at);
CREATE INDEX question_log_asked_at_idx ON question_log (asked_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON question_log TO rag_session;
