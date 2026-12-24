import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import asyncpg

os.environ.setdefault("GEMINI_API_KEY", "test")
from app.rag import embeddings as emb
from app.rag.models import CodeChunk
from app.llm.db.connection import set_db_pool
from app.services import ingestion


class BatchTests(unittest.TestCase):
    def test_limits(self):
        chunks = [SimpleNamespace(source="abcdef") for _ in range(5)]
        for size, tokens in [(2, 100), (100, 4)]:
            batches = list(emb.create_batches(chunks, size, tokens))
            self.assertEqual([n for _, n in batches], [4, 4, 2])

    def test_window(self):
        for rpm, tpm in [(2, 100), (100, 4)]:
            now = [0]
            def sleep(delay):
                now[0] += delay
            limiter = emb.EmbeddingRateLimiter(rpm, tpm, lambda: now[0], sleep)
            limiter.acquire(2)
            limiter.acquire(2)
            self.assertEqual(now[0], 0)
            limiter.acquire(2)
            self.assertEqual(now[0], 60)

    def test_retry(self):
        error = RuntimeError("429")
        error.details = {"error": {"details": [{"retryDelay": "30s"}]}}
        with patch.object(emb, "client") as client, patch.object(emb, "limiter") as limiter, patch.object(emb.time, "sleep") as sleep:
            client.models.embed_content.side_effect = [error, ValueError("stop")]
            with self.assertRaisesRegex(ValueError, "stop"):
                emb.create_embedding("question")
            sleep.assert_called_once_with(30)
            self.assertEqual(limiter.acquire.call_count, 2)


@unittest.skipUnless(os.getenv("TEST_PG_DSN"), "requires isolated PostgreSQL")
class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume(self):
        pool = await asyncpg.create_pool(os.environ["TEST_PG_DSN"], min_size=1, max_size=1)
        self.addAsyncCleanup(pool.close)
        set_db_pool(pool)
        self.addCleanup(set_db_pool, None)
        migrations = Path(__file__).resolve().parents[1] / "migrations"
        async with pool.acquire() as db:
            # Temporary tables and float arrays allow testing without pgvector.
            schema = (migrations / "1791302442249_create-code-chunks.sql").read_text()
            schema = schema.split(";", 1)[1].replace("vector(1536)", "real[]")
            await db.execute(schema.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE"))
            await db.execute((migrations / "1791302442250_ingestion.sql").read_text().replace("CREATE TABLE", "CREATE TEMP TABLE"))
        chunks = [CodeChunk("", "repo", "sha", "session", "a.py", "python", None, None, None, i, i, str(i), "1", "1") for i in range(2)]
        def embed(batch):
            return [(batch[0], [1.0] * 1536)]
        with patch.object(ingestion, "create_batches", lambda chunks: emb.create_batches(chunks, 1)):
            with patch.object(ingestion, "embed_batch", side_effect=[embed(chunks), RuntimeError("429")]):
                with self.assertRaisesRegex(RuntimeError, "429"):
                    await ingestion.index_chunks(chunks)
            self.assertEqual(await pool.fetchval("SELECT count(*) FROM code_chunks"), 0)
            self.assertEqual(await pool.fetchval("SELECT count(*) FROM staged_chunks"), 1)
            with patch.object(ingestion, "embed_batch", side_effect=embed) as mock:
                await ingestion.index_chunks(chunks)
                mock.assert_called_once_with([chunks[1]])
            self.assertEqual(await pool.fetchval("SELECT count(*) FROM code_chunks"), 2)
            self.assertEqual(await pool.fetchval("SELECT count(*) FROM staged_chunks"), 0)
            self.assertEqual(await pool.fetchval("SELECT status FROM ingestion_jobs"), "completed")
