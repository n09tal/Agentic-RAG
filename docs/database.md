# Database

PostgreSQL 17 with the `vector` (pgvector) and `pg_trgm` extensions. The schema is created by the
numbered SQL files in `db/migrations`, applied in order by `uv run python -m db.migrate`. Applied
migrations are recorded in `schema_migrations` with a checksum; an applied file must never be edited
(add a new migration instead).

```mermaid
erDiagram
    products ||--o{ reviews : "parent_asin"
    reviews ||--o{ review_chunks : "review_id"
    reviews ||--o{ review_aspects : "review_id"

    products {
        text parent_asin PK
        text title
        text brand
        text model_number
        text category
        numeric recorded_price "historical, not current"
    }
    reviews {
        text review_id PK
        text parent_asin FK
        text asin
        smallint rating "1-5"
        timestamptz reviewed_at
        text title
        text body "verbatim"
        text snapshot_id
        text source_file
        int source_line
        text label_status
        text label_version
    }
    review_chunks {
        text chunk_id PK
        text review_id FK
        smallint chunk_no
        int char_start
        int char_end
        text chunk_text
        vector embedding "1536 dims"
    }
    review_aspects {
        text review_id FK
        text aspect "battery / noise_cancellation / comfort"
        text sentiment "positive / negative / neutral / mixed"
        text evidence_quote
        text label_version
    }
```

| Table | Grain | Used for |
|---|---|---|
| `products` | one row per parent product | identifying products |
| `reviews` | one row per approved English review | showing the original text; counting reviews |
| `review_chunks` | one row per chunk of a review | semantic search; every chunk points back to its review and character range |
| `review_aspects` | one row per review, aspect and label version | counting reviews that mention or complain about an aspect |

## Constraints that protect the data
- `reviews_approved_english_only`: only approved English reviews can be stored.
- `UNIQUE (source_file, source_line)` on `reviews` and `UNIQUE (review_id, chunk_no)` on
  `review_chunks`: re-running an import cannot create duplicates.
- `PRIMARY KEY (review_id, aspect, label_version)` on `review_aspects`: one label per review and
  aspect within a label version; older versions are kept for comparison.
- Rating, aspect, sentiment and label status are limited to their allowed values with `CHECK`.

## Tests
Database tests use the `fresh_database_url` fixture (`tests/conftest.py`), which creates an empty
database with a random name for each test and drops it afterwards, so tests never touch development data.

## Importing a snapshot
`uv run python -m ingest.import_snapshot --data-dir <data dir> --snapshot-id demo-v1`

1. Refuses to start unless the local snapshot file matches the checksum in `snapshots/<id>.json`.
2. Upserts the products and inserts the reviews in **one transaction** (`ON CONFLICT DO NOTHING`,
   so a re-run inserts nothing).
3. Reads the reviews back and compares product, rating, title and body with the snapshot; any
   difference (same id, different content) aborts the import.
4. Checks reviews per product against the manifest counts; a mismatch aborts the import.

If a check fails, the transaction is rolled back and nothing is imported.

| | Sony WH-1000XM5 | Sennheiser Momentum 4 |
|---|---|---|
| Reviews imported from `demo-v1` | 797 | 322 |
| Second run | 0 new | 0 new |
| Recorded (historical) price | $398.00 | $299.95 |

## DB-01 acceptance: one review counts as one complaint
`tests/test_db01.py` loads R17, a real approved review (fixture `tests/fixtures/r17.json`, user id removed),
into an empty test database. Two of its three chunks criticize the same aspect (pressure and pain
around the ears); one manual negative `comfort` label (`label_version = manual-db01`) is added.

| Step | Check | Result |
|---|---|---|
| 1 Load | rows in `reviews` / `review_chunks` / `review_aspects`; every chunk equals `body[char_start:char_end]` | 1 / 3 / 1; 0 mismatches |
| 2 Retrieve | two known negative excerpts | 2 different chunks, both pointing to the same review |
| 3 Count | complaining reviews / labeled reviews | 1 / 1 (joining chunks to labels would wrongly give 3) |
| 4 Re-run | load the same data again | 0 new rows; still 1 / 3 / 1 and 1 complaint |

Complaints are counted with `count(DISTINCT review_id)` on `review_aspects`, filtered by product,
labeled status and label version, never by joining chunks to labels.

## Chunking reviews
`uv run python -m ingest.chunk_reviews --snapshot-id demo-v1`

- A review of at most 800 characters stays one chunk. Longer reviews are split at paragraph breaks
  (`<br />`), long paragraphs are packed sentence by sentence (at most 800 characters), and pieces
  under 200 characters are merged with a neighbour when the result still fits.
- Every chunk is a verbatim slice of the stored body (`chunk_text == body[char_start:char_end]`),
  so any quote can be located in the original review.
- All chunks are written in one transaction. A re-run inserts nothing; if stored chunks differ from
  the current rules the run aborts, because rebuilding chunks would also discard their embeddings.
- `demo-v1`: 1,119 reviews -> 1,874 chunks (287 reviews split).
- The rules are frozen per snapshot. Changing them means rebuilding chunks and embeddings.

## Embedding chunks
`uv run python -m ingest.embed_chunks --snapshot-id demo-v1`

- Model: `gemini-embedding-2`, 1,536 dimensions. The input is the review title plus the chunk text
  with HTML removed; the stored `chunk_text` stays verbatim.
- Only chunks without an embedding are sent to the API, and every batch is saved immediately, so an
  interrupted run (for example when the free quota runs out) resumes without paying twice.
- `embedding_model` records which model produced each vector; a run with another model is rejected,
  because vectors of different models cannot be compared.

## Searching reviews
`backend/tools/amazon/search_reviews.py` returns the chunks of one product that are closest in meaning
to a question (cosine distance, `<=>`).

- Exact search: there is no vector index, so the question is compared with every chunk of the product.
  This is the baseline for the later HNSW experiment.
- Only chunks of the public snapshot that were embedded with the current model are searched.
- Every hit carries `review_id`, `char_start` and `char_end`, so it can be shown in the original review.
- `uv run python -m evals.exact_search --save` runs three fixed questions and saves chunk ids and
  scores (no review text) to `evals/results/`.

## Labeling aspects
`uv run python -m ingest.label_aspects --snapshot-id demo-v1`

- Gemini labels each review for three aspects (`battery`, `noise_cancellation`, `comfort`) with a
  sentiment (`positive`, `negative`, `neutral`, `mixed`) and an evidence quote.
- A label is kept only if its quote appears verbatim in the review and no aspect repeats; otherwise
  the review is marked `failed` and retried on the next run.
- `label_status`: `labeled` with no aspect rows means "processed, none of the three aspects
  mentioned"; `unlabeled` means not processed yet; `failed` means the labels did not pass the checks.
- `label_version` is `aspects-v1/<model>`. A run with another version is rejected, so labels of
  different prompts or models are never counted together.
- Reviews go to Gemini 50 at a time and each batch is saved at once, so a run stopped by the free
  quota resumes without paying twice.
- Manual check: `uv run python -m evals.review_labels` shows 30 labeled reviews (first some that
  praise one aspect and criticize another, and some with no aspect) and records whether all labels
  are right. Verdicts go to `evals/results/label_review_aspects-v1.json` (ids and labels only).

## Complaint rates
`backend/tools/amazon/aspect_stats.py` counts, for one product and one aspect, the reviews behind
every rate. `uv run python -m evals.aspect_rates` prints them for both demo products.

- Only the public snapshot and one fixed label version (`label_version` in `backend/config.py`)
  are counted. Counts are per review (`count(DISTINCT review_id)`), never per chunk.
- **Complaint rate** = reviews labeled `negative` on the aspect ÷ labeled reviews of the product.
  **Among mentions** = the same numerator ÷ labeled reviews that mention the aspect.
- `mixed` counts as a mention but not as a complaint; it is reported separately.
- `unlabeled` and `failed` reviews are outside both denominators. Status `partial_coverage` means
  the rate covers only the labeled reviews; `insufficient_data` means no labeled review, so there is
  no rate.

## Conversations
Created by `0004_chat_sessions.sql` for the web page ([how they are used](agent.md#conversations-and-product-choices)).

| Table | Grain | Used for |
|---|---|---|
| `chat_sessions` | one row per anonymous conversation (one browser tab) | the previous question and its products, for follow-ups |
| `pending_clarifications` | one row per "Which product did you mean?" | accepting one click on one of its candidates |

- `session_hash` is the SHA-256 of the token the page holds; the token itself is never stored.
- A choice is valid until `expires_at`, compared with the database clock, so every backend process agrees.
- `consumed_at` and `chosen_asin` are set together by the click that claims the choice
  (`pending_clarifications_choice_when_consumed`). Handled choices are kept for checking; rows a day past
  `expires_at` are deleted 100 at a time whenever new candidates are saved.
- Deleting a conversation deletes its choices (`ON DELETE CASCADE`). Conversations older than 7 days are
  deleted 100 at a time when a new one starts.

## Question log
Created by `0006_question_log.sql` for the limits of the public page ([limits](agent.md#limits)).
One row per question that started a run: `client_hash` (SHA-256 of the visitor's address), `asked_at`, and
`model_calls`, which stays empty until the run reports it. Rows older than two days are deleted 100 at a
time whenever a question is counted. Only `rag_session` writes it.

## Database accounts
Created by `0005_runtime_roles.sql`. The running backend does not use the owner account of
`DATABASE_URL`; that one is for migrations, imports, labeling and evaluations.

| Account | Setting | Used by | May |
|---|---|---|---|
| `rag_readonly` | `READONLY_DATABASE_URL` | the three tools (also inside the MCP tool server), `/products`, `/reviews`, `/ready` | read `products`, `reviews`, `review_chunks`, `review_aspects` |
| `rag_session` | `SESSION_DATABASE_URL` | `/sessions`, `/chat`, `/chat/choice`, counting questions | read, write and delete `chat_sessions`, `pending_clarifications` and `question_log`; read `parent_asin` and `title` of `products` |

- Every statement of both accounts stops after 5 s (`statement_timeout`). A tool whose query is stopped
  reports "the database query timed out". One question can run several statements, so the agent also has
  its own time limit.
- Transactions of `rag_readonly` are read-only by default, a second guard next to its grants.
- The tool server gets only the `rag_readonly` URL; it never sees the other two accounts.
- The migration creates the accounts without a password, so they cannot log in. `uv run python -m db.roles`
  sets the passwords from the two URLs in `.env`. Without those URLs, the backend falls back to
  `DATABASE_URL`.
- `tests/test_roles.py` checks what each account may and may not do.
