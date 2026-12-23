# ADR 0003: Store embeddings in PostgreSQL with pgvector, not in a dedicated vector database

- **Status:** Accepted
- **Date:** 2026-12-23 (records a decision already in place since the first RAG work)

## Context

FareDesk answers questions about the fare rules in `data/fare_rules/` with retrieval-augmented generation. The rules are split into chunks, each chunk is embedded locally with fastembed (`paraphrase-multilingual-MiniLM-L12-v2`, 384 dimensions), and a search returns the `k` chunks closest to the question.

The project already uses PostgreSQL for the business data: the `bookings` table is the source of truth for every customer request. We needed a place to store the chunk vectors and search them by similarity.

The data is small. The 7 documents have about 170 headings in total, so the `fare_rule_chunks` table holds a few hundred rows, even with two chunk strategies (`section` and `fixed`) stored side by side.

Every search also filters on ordinary columns: one `chunk_strategy`, and one fare family plus the special cases (`fare_family IN (..., 'all')`). The retrieval eval (`evals/results/h2_retrieval.md`) showed that the family filter improves MRR from 0.422 to 0.459, so filtering is part of retrieval, not an extra.

## Decision

Embeddings live in PostgreSQL through the `pgvector` extension, in the same database as the bookings.

- The Docker image is `pgvector/pgvector:pg17`, and `db/migrations/001_bookings.sql` runs `CREATE EXTENSION IF NOT EXISTS vector`.
- `fare_rule_chunks` (`db/migrations/002_fare_rule_chunks.sql`) stores the text, its metadata and an `embedding vector(384)` column in the same row.
- An HNSW index with `vector_cosine_ops` serves the nearest-neighbour search, and a B-tree index on `(chunk_strategy, fare_family)` serves the filters.
- `src/faredesk/rag/search.py` runs one plain SQL query: the `WHERE` clause applies the filters, `ORDER BY embedding <=> query` ranks by cosine distance, and `1 - distance` is returned as the score.

## Alternatives considered

- **A dedicated vector database (Qdrant, Weaviate, Milvus, Chroma):** built for large vector collections, with their own filtering, sharding and hybrid search. Rejected because:
  - It adds a second service to run, configure, back up and keep in sync with PostgreSQL, for a few hundred vectors.
  - Chunks and their metadata would live in two places, or be copied into the vector store's payload format.
  - It adds a client library and a query API to learn and to hide behind an abstraction. ADR 0001 chose to keep the stack small and visible; one SQL query that we can read and run in `psql` fits that goal better.
- **A managed vector service (Pinecone and similar):** the same objections, plus an external account, network latency, cost and our data leaving the machine. The project runs locally with no API key for embeddings.
- **In-memory search (NumPy or a FAISS index in the process):** the simplest option at this size. Rejected because the index would be rebuilt on every start, it would not be shared between the CLI commands and the evals, and the metadata filters would be written by hand instead of in SQL.

## Consequences

- **Positive:**
  - One database and one connection for bookings and rules. A future step that joins a booking with the rules that apply to its fare family is plain SQL.
  - Metadata filters and vector ranking in the same query, with transactions: `replace_chunks` swaps one strategy's chunks atomically.
  - Ordinary tools work: migrations, `psql`, backups and tests use what we already have.
  - Nothing new to learn beyond one extension, three operators and one index type.
- **Negative:**
  - HNSW is approximate, and a selective `WHERE` filter is applied after the index scan, so a filtered query can return fewer than `k` rows. At a few hundred rows the planner can just scan the table, so this does not affect us now, but it would at scale (pgvector's iterative index scans or partial indexes per family are the usual fixes).
  - The vector size is fixed in the schema (`vector(384)`). Changing the embedding model to another dimension needs a migration and a full re-ingest.
  - Vector search and the business data share CPU and memory. A heavy ingest or a large index could slow down booking queries.
  - pgvector has no built-in hybrid search. Lexical search (PostgreSQL full-text search) can be combined in SQL, but we would write the score fusion ourselves.
- **Revisit** if the corpus grows to millions of vectors, if search latency or recall with filters degrades, if vector load starts to affect the bookings workload, or if we need features PostgreSQL does not give us cheaply, such as built-in hybrid ranking or multi-vector search.
