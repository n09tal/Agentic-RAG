-- The accounts the running backend uses, so that a bug or a bad tool argument cannot change the data.
--   rag_readonly: the three tools and the review pages. Reads the four review tables, nothing else.
--   rag_session:  conversations and product choices. Writes only those two tables.
-- Imports, labeling and migrations keep using the owner account of DATABASE_URL.
-- Roles belong to the whole server, so they are created once; `uv run python -m db.roles` lets them log in.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rag_readonly') THEN
        CREATE ROLE rag_readonly NOLOGIN;
        -- Every statement stops after 5 s; one question can run several, so the agent has its own limit.
        ALTER ROLE rag_readonly SET statement_timeout = '5s';
        ALTER ROLE rag_readonly SET default_transaction_read_only = on;
    END IF;
EXCEPTION WHEN duplicate_object THEN
    NULL; -- created at the same moment by another migration run
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rag_session') THEN
        CREATE ROLE rag_session NOLOGIN;
        ALTER ROLE rag_session SET statement_timeout = '5s';
    END IF;
EXCEPTION WHEN duplicate_object THEN
    NULL;
END
$$;

GRANT SELECT ON products, reviews, review_chunks, review_aspects TO rag_readonly;

GRANT SELECT, INSERT, UPDATE, DELETE ON chat_sessions, pending_clarifications TO rag_session;
GRANT SELECT (parent_asin, title) ON products TO rag_session; -- a click is checked against the product list
