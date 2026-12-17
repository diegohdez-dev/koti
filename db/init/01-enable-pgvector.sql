-- Runs only the first time the database volume is created.
-- Enables pgvector so we can store and search embeddings (stage 2).
CREATE EXTENSION IF NOT EXISTS vector;
