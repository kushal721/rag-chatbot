# 0003. Gemini embeddings + pgvector hybrid search in Supabase

Date: 2026-11-28 · Status: Accepted

## Context
We need embeddings and a vector store at $0, with good retrieval for exact terms (trek names, permit names) as well as meaning.

## Decision
- Embeddings: Gemini `gemini-embedding-001` (free tier), output dimension 768, behind `app/embeddings.py`.
- Store vectors in the same Supabase Postgres as everything else, using pgvector (HNSW, cosine).
- Retrieval is **hybrid**: pgvector similarity + Postgres full-text search, merged with reciprocal rank fusion.

## Consequences
- One database for documents, logs, verified answers and live data — simple joins, one backup, one bill ($0).
- Full-text search catches exact names and numbers that embeddings sometimes miss.
- Changing the embedding model or dimension requires a migration and full re-ingest; `EMBEDDING_DIM` must match the column type.
- Free-tier embedding limits are fine for a demo corpus and low traffic; documents are embedded once at upload.

## Alternatives considered
- Dedicated vector DB (Pinecone, Qdrant Cloud) — another service and account for no gain at this size.
- Local embedding model on Render — too heavy for the free instance's memory.
- Vector-only search — weaker on exact terms.
