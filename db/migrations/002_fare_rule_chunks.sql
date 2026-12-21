-- Chunks of the conditions-of-carriage documents in data/fare_rules/, with their embeddings,
-- for retrieval. The same document can be stored twice, once per chunk strategy, to compare them.
CREATE TABLE fare_rule_chunks (
    id             serial       PRIMARY KEY,
    doc_id         text         NOT NULL,
    fare_family    text         NOT NULL CHECK (fare_family IN ('Basic', 'Classic', 'Flex', 'all')),
    section_number text         NOT NULL,  -- for example '4.2'
    heading        text         NOT NULL,
    content        text         NOT NULL,  -- text of the chunk
    context_prefix text         NOT NULL,  -- 'document title > section', prepended before embedding
    chunk_strategy text         NOT NULL CHECK (chunk_strategy IN ('section', 'fixed')),
    embedding      vector(384)  NOT NULL,
    created_at     timestamptz  NOT NULL DEFAULT now()
);

-- Approximate nearest-neighbour search by cosine distance (the <=> operator).
CREATE INDEX fare_rule_chunks_embedding_hnsw_idx
    ON fare_rule_chunks USING hnsw (embedding vector_cosine_ops);

-- Filters applied before ranking: one chunk strategy and one fare family (or 'all').
CREATE INDEX fare_rule_chunks_strategy_family_idx
    ON fare_rule_chunks (chunk_strategy, fare_family);
