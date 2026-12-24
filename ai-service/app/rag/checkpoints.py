"""Durable checkpoints. Only the final transaction touches searchable rows."""
from hashlib import sha256
import json
from uuid import uuid4

from app.llm.db.connection import get_db
from app.rag.embeddings import EMBEDDING_DIMENSION, EMBEDDING_MODEL

COLUMNS = """id, repository_id, commit_sha, session_id, file_path, language,
             symbol_name, symbol_type, parent_symbol, start_line, end_line,
             source, parser_version, chunker_version, embedding"""


def manifest(chunks):
    # Include position to distinguish identical symbols within a file.
    digest = sha256(f"{EMBEDDING_MODEL}:{EMBEDDING_DIMENSION}:RETRIEVAL_DOCUMENT".encode())
    for index, chunk in enumerate(chunks):
        fields = vars(chunk).copy()
        del fields["id"]
        chunk.id = sha256(json.dumps([index, fields], sort_keys=True).encode()).hexdigest()
        digest.update(chunk.id.encode())
    return digest.hexdigest()


async def claim(job, chunks):
    owner = uuid4()
    async with get_db() as db, db.transaction():
        # A retry takes ownership; stale workers cannot stage or publish.
        await db.execute("""
            INSERT INTO ingestion_jobs
                (id, repository_id, commit_sha, owner, status, total_chunks)
            VALUES ($1,$2,$3,$4,'indexing',$5)
            ON CONFLICT (id) DO UPDATE SET
                owner=EXCLUDED.owner, status='indexing', updated_at=now(),
                processed_chunks=CASE WHEN ingestion_jobs.status='completed'
                                      THEN 0 ELSE ingestion_jobs.processed_chunks END
        """, job, chunks[0].repository_id, chunks[0].commit_sha, owner, len(chunks))
        rows = await db.fetch("SELECT id FROM staged_chunks WHERE job_id=$1", job)
        return owner, {row["id"] for row in rows}


async def stage(job, owner, batch):
    async with get_db() as db, db.transaction():
        updated = await db.fetchval("""
            UPDATE ingestion_jobs SET processed_chunks=processed_chunks+$3, updated_at=now()
            WHERE id=$1 AND owner=$2 AND status='indexing' RETURNING id
        """, job, owner, len(batch))
        if not updated:
            raise RuntimeError("Ingestion superseded")
        await db.executemany(f"""
            INSERT INTO staged_chunks ({COLUMNS}, job_id)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
        """, [(c.id, c.repository_id, c.commit_sha, c.session_id, c.file_path,
               c.language, c.symbol_name, c.symbol_type, c.parent_symbol,
               c.start_line, c.end_line, c.source, c.parser_version,
               c.chunker_version, vector, job) for c, vector in batch])


async def publish(job, owner):
    async with get_db() as db, db.transaction():
        row = await db.fetchrow("""
            SELECT repository_id, commit_sha, total_chunks FROM ingestion_jobs
            WHERE id=$1 AND owner=$2 AND status='indexing'
              AND processed_chunks=total_chunks FOR UPDATE
        """, job, owner)
        if not row:
            raise RuntimeError("Incomplete or superseded ingestion")
        repo, commit, expected = row
        await db.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", repo + ":" + commit)
        await db.execute("DELETE FROM code_chunks WHERE repository_id=$1 AND commit_sha=$2", repo, commit)
        result = await db.execute(f"""
            INSERT INTO code_chunks ({COLUMNS})
            SELECT {COLUMNS} FROM staged_chunks WHERE job_id=$1
        """, job)
        if result != f"INSERT 0 {expected}":
            raise RuntimeError("Incomplete staged index")
        await db.execute("DELETE FROM staged_chunks WHERE job_id=$1", job)
        await db.execute("UPDATE ingestion_jobs SET status='completed', updated_at=now() WHERE id=$1", job)


async def fail(job, owner):
    async with get_db() as db:
        await db.execute("""
            UPDATE ingestion_jobs SET status='failed', updated_at=now()
            WHERE id=$1 AND owner=$2 AND status='indexing'
        """, job, owner)
