
import os
from app.rag.rate_limiter import EmbeddingRateLimiter
import time
import random
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from app.rag.models import CodeChunk


load_dotenv(
    dotenv_path=Path(__file__).resolve().parents[2] / ".env"
)


EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIMENSION = 1536
DEFAULT_BATCH_SIZE = int(os.getenv("EMBEDDING_BATCH_SIZE", "100"))
limiter = EmbeddingRateLimiter(
    int(os.getenv("EMBEDDING_RPM", "10")),
    int(os.getenv("EMBEDDING_TPM", "80000")),
)
MAX_BATCH_TOKENS = min(int(os.getenv("EMBEDDING_BATCH_TOKENS", "20000")), limiter.tpm)
MAX_RETRIES = 5


client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY")
)


def _embed_with_retry(
    texts: list[str],
    task_type: str,
) -> list[list[float]]:
    """
    Generate embeddings for multiple texts in one API request.
    Retries temporary rate-limit errors.
    """

    tokens = sum(estimate_tokens(text) for text in texts)
    for attempt in range(MAX_RETRIES):
        limiter.acquire(tokens)

        try:
            response = client.models.embed_content(
                model=EMBEDDING_MODEL,
                contents=texts,
                config=types.EmbedContentConfig(
                    output_dimensionality=EMBEDDING_DIMENSION,
                    task_type=task_type,
                ),
            )

            embeddings_data = response.embeddings

            if len(embeddings_data) != len(texts):
                raise ValueError(
                    f"Expected {len(texts)} embeddings, "
                    f"got {len(embeddings_data)}"
                )

            embeddings = []

            for embedding_data in embeddings_data:

                embedding = embedding_data.values

                if len(embedding) != EMBEDDING_DIMENSION:
                    raise ValueError(
                        f"Expected {EMBEDDING_DIMENSION} dimensions, "
                        f"got {len(embedding)}"
                    )

                embeddings.append(embedding)

            return embeddings

        except Exception as e:

            if getattr(e, "code", None) != 429 and "429" not in str(e):
                raise

            if attempt == MAX_RETRIES - 1:
                raise

            wait_time = (
                2 ** attempt * 5
                + random.uniform(0, 2)
            )

            details = getattr(e, "details", None) or []
            if isinstance(details, dict):
                details = details.get("error", details).get("details", [])
            for detail in details:
                if isinstance(detail, dict):
                    delay = str(detail.get("retryDelay", "")).removesuffix("s")
                    try:
                        wait_time = max(wait_time, float(delay))
                    except ValueError:
                        pass

            print(
                f"Gemini rate limit reached. "
                f"Retrying in {wait_time:.2f} seconds."
            )

            time.sleep(wait_time)


def create_embedding(text: str) -> list[float]:
    """
    Create an embedding for a single user query.
    """

    if not text or not text.strip():
        raise ValueError(
            "Cannot create embedding for empty text"
        )

    embeddings = _embed_with_retry(
        [text],
        "RETRIEVAL_QUERY",
    )

    return embeddings[0]


def estimate_tokens(text: str) -> int:
    # Approximation for source code, not a tokenizer.
    return (len(text) + 2) // 3


def create_batches(chunks, batch_size=DEFAULT_BATCH_SIZE, max_tokens=MAX_BATCH_TOKENS):
    if not 1 <= batch_size <= 100 or max_tokens <= 0:
        raise ValueError("Invalid embedding batch limits")
    batch, total = [], 0
    for chunk in chunks:
        if not chunk.source or not chunk.source.strip():
            raise ValueError(f"Empty chunk: {chunk.id}")
        tokens = estimate_tokens(chunk.source)
        if tokens > max_tokens:
            raise ValueError(f"Chunk exceeds embedding batch budget: {chunk.id}")
        if batch and (len(batch) >= batch_size or total + tokens > max_tokens):
            yield batch, total
            batch, total = [], 0
        batch.append(chunk)
        total += tokens
    if batch:
        yield batch, total


def embed_batch(batch: list[CodeChunk]):
    vectors = _embed_with_retry([c.source for c in batch], "RETRIEVAL_DOCUMENT")
    return list(zip(batch, vectors, strict=True))


def create_embeddings(
    chunks: list[CodeChunk], batch_size: int = DEFAULT_BATCH_SIZE,
) -> list[tuple[CodeChunk, list[float]]]:
    return [pair for batch, _ in create_batches(chunks, batch_size)
            for pair in embed_batch(batch)]
