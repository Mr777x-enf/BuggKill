"""Run from ai-service: python -m evals.repos [seed|run|all|check]."""
import argparse
import ast
import asyncio
import json
import os
import re
from pathlib import Path
from statistics import mean

import asyncpg
from langsmith import tracing_context
from pgvector.asyncpg import register_vector

from app.llm.db.connection import set_db_pool
from app.rag.context_builder import build_context
from app.rag.recursive_splitter import recursive_split_chunk
from app.rag.registry import parser_registry
from app.rag.retriever import search_similar_chunks
from app.rag.vector_store import store_chunks

HERE = Path(__file__).parent


def load(selected=None):
    examples = []
    for folder in sorted((HERE / "datasets").iterdir()):
        if not folder.is_dir() or selected and selected != folder.name:
            continue
        repo = json.loads((folder / "repository.json").read_text(encoding="utf-8"))
        for case in json.loads((folder / "ground_truth.json").read_text(encoding="utf-8")):
            if repo.keys() & case.keys() or not repo["repository_id"].startswith("eval:"):
                raise ValueError(folder)
            re.compile(case["pattern"])
            examples.append({**repo, **case})
    if not examples or len({c["id"] for c in examples}) != len(examples):
        raise ValueError("No cases or duplicate case IDs")
    return examples



def parse(repo):
    chunks = []
    for path, source in repo["files"].items():
        if path.endswith(".py"):
            ast.parse(source)
        parser = parser_registry.get_parser(path)
        for node in parser.parse_file(
            file_path=path, source=source, repository_id=repo["repository_id"],
            commit_sha=repo["commit_sha"], session_id=repo["session_id"]
        ):
            chunks.extend(recursive_split_chunk(node))
    if len(chunks) <= 5 or not any(
        c.file_path == repo["expected_file"] and c.symbol_name == repo["expected_symbol"]
        for c in chunks
    ):
        raise ValueError(f"Invalid fixture: {repo['repository_id']}")
    return chunks


async def seed(chunks):
    from app.rag.embeddings import create_embeddings

    embedded = await asyncio.to_thread(create_embeddings, chunks)
    if len(embedded) != len(chunks):
        raise RuntimeError("Missing embeddings")
    await store_chunks(embedded)


async def evaluate(repo):
    from app.llm.model import ask_llm
    from app.rag.embeddings import create_embedding

    rid, sha = repo["repository_id"], repo["commit_sha"]
    case = {k: v for k, v in repo.items() if k != "files"}
    question = case["question"]
    hits = await search_similar_chunks(
        query_embedding=await asyncio.to_thread(create_embedding, question),
        query_text=question, repository_id=rid, commit_sha=sha, limit=5)
    if len(hits) != 5 or any((h["repository_id"], h["commit_sha"]) != (rid, sha) for h in hits):
        raise RuntimeError("Missing or cross-repository results")
    rank = next((i for i, h in enumerate(hits, 1)
                 if h["file_path"] == case["expected_file"]
                 and h["symbol_name"] == case["expected_symbol"]), None)
    print(rid, "retrieved:", [h["file_path"] for h in hits], "rank:", rank, flush=True)
    from google.genai.errors import APIError
    for attempt in range(3):
        try:
            async with asyncio.timeout(90):
                answer = await ask_llm(question=question, context=build_context(hits))
            break
        except (TimeoutError, APIError, RuntimeError):
            if attempt == 2:
                raise
            await asyncio.sleep(5 * (attempt + 1))
    if not answer.strip():
        raise RuntimeError("Empty answer")
    scores = {"hit_at_5": int(rank is not None), "rr_at_5": 1 / rank if rank else 0,
              "fix_pattern": int(bool(re.search(case["pattern"], answer, re.I)))}
    scores["composite"] = mean(scores.values())
    return dict(case=case, retrieved_contexts=[h["source"] for h in hits],
                files=[h["file_path"] for h in hits], response=answer, scores=scores)


async def main(mode, selected=None):
    cases = load(selected)
    repos = {}
    for case in cases:
        parse(case)
        repos[case["repository_id"], case["commit_sha"]] = case
    chunks = [c for repo in repos.values() for c in parse(repo)]
    if len({c.id for c in chunks}) != len(chunks):
        raise ValueError("Duplicate chunk IDs")
    print(len(repos), "repositories,", len(cases), "cases,", len(chunks), "chunks", flush=True)
    if mode == "check":
        return
    async with asyncpg.create_pool(
        os.environ["DATABASE_URL"], init=register_vector, min_size=1, max_size=3,
        server_settings={"search_path": "public"},
    ) as pool:
        set_db_pool(pool)
        try:
            if mode in ("seed", "all"):
                existing = await pool.fetch(
                    "SELECT id, repository_id, commit_sha, source FROM public.code_chunks WHERE id=ANY($1::text[]) AND embedding IS NOT NULL",
                    [c.id for c in chunks])
                indexed = {r["id"]: r for r in existing}
                for c in chunks:
                    if c.id in indexed and tuple(indexed[c.id])[1:] != (c.repository_id, c.commit_sha, c.source):
                        raise ValueError("Changed chunk: bump commit_sha and session_id")
                missing = [c for c in chunks if c.id not in indexed]
                if missing:
                    await seed(missing)
            for repo in repos.values():
                count = await pool.fetchval(
                    "SELECT count(*) FROM public.code_chunks WHERE repository_id=$1 AND commit_sha=$2 AND embedding IS NOT NULL",
                    repo["repository_id"], repo["commit_sha"])
                print(repo["repository_id"], count, "stored vectors")
                if count != len(parse(repo)):
                    raise RuntimeError("Unexpected stored chunk count")
            if mode == "seed":
                return
            rows = []
            for start in range(0, len(cases), 2):
                rows.extend(await asyncio.gather(*(evaluate(c) for c in cases[start:start+2])))
            for row in rows:
                print(row["scores"], flush=True)
            averages = {k: mean(r["scores"][k] for r in rows) for k in rows[0]["scores"]}
            print(averages)
            (HERE / "repos-results.json").write_text(json.dumps(
                dict(averages=averages, results=rows), indent=2), encoding="utf-8")
        finally:
            set_db_pool(None)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("mode", choices=["check", "seed", "run", "all"])
    cli.add_argument("--repo")
    args = cli.parse_args()
    with tracing_context(enabled=False):
        asyncio.run(main(args.mode, args.repo))
