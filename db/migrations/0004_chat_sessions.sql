-- One row per anonymous conversation (one browser tab). The token the page holds is never stored, only its hash.
CREATE TABLE chat_sessions (
    session_hash  TEXT PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_question TEXT,
    products      JSONB NOT NULL DEFAULT '{}'  -- confirmed products of the last answer: parent_asin -> title
);

-- One row per "Which product did you mean?". A click can start a new run only once, before expires_at.
CREATE TABLE pending_clarifications (
    request_id    TEXT PRIMARY KEY,
    session_hash  TEXT NOT NULL REFERENCES chat_sessions (session_hash) ON DELETE CASCADE,
    question      TEXT NOT NULL,
    candidate_ids TEXT[] NOT NULL CHECK (cardinality(candidate_ids) > 0),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at    TIMESTAMPTZ NOT NULL,
    consumed_at   TIMESTAMPTZ,
    chosen_asin   TEXT,
    CONSTRAINT pending_clarifications_choice_when_consumed CHECK ((consumed_at IS NULL) = (chosen_asin IS NULL))
);

CREATE INDEX pending_clarifications_session_idx ON pending_clarifications (session_hash);
