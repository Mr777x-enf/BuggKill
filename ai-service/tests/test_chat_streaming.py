import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from langsmith import tracing_context

from app.routes.chat import ChatRequest, chat


class ChatStreamingTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_chunk_before_completion(self):
        resume = asyncio.Event()

        async def chunks():
            yield SimpleNamespace(text=None)
            yield SimpleNamespace(text="Hello")
            await resume.wait()
            yield SimpleNamespace(text=" world")

        with (
            tracing_context(enabled=False),
            patch("app.agent.nodes.retrieve.create_embedding", return_value=[]),
            patch("app.agent.nodes.retrieve.search_similar_chunks", return_value=[]),
            patch("app.llm.model.client") as client,
        ):
            async def generate(**kwargs):
                return chunks()

            client.aio.models.generate_content_stream = generate
            response = await chat(ChatRequest(
                session_id="test", question="hello", repository_id="repo", commit_sha="abc"
            ))
            events = response.body_iterator
            async with asyncio.timeout(10):
                first = await anext(events)
                self.assertEqual(json.loads(first[6:]), {"type": "token", "content": "Hello"})
                resume.set()
                rest = [json.loads(event[6:]) async for event in events]
            self.assertEqual(rest[0], {"type": "token", "content": " world"})
            self.assertEqual(rest[1]["type"], "done")
            self.assertEqual(rest[1]["answer"], "Hello world")

