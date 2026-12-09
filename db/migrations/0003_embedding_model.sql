ALTER TABLE review_chunks
    ADD COLUMN embedding_model TEXT,
    ADD CONSTRAINT review_chunks_embedding_has_model
        CHECK ((embedding IS NULL) = (embedding_model IS NULL));