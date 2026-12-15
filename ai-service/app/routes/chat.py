
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
import json

from app.services.chat import process_chat


router = APIRouter()


class ConversationMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    session_id: str
    question: str
    repository_id: str
    commit_sha: str
    conversation_history: list[ConversationMessage] = Field(default_factory=list)


@router.post("/")
async def chat(request: ChatRequest):

    async def generate():

        async for event in process_chat(
            session_id=request.session_id,
            question=request.question,
            repository_id=request.repository_id,
            commit_sha=request.commit_sha,
            conversation_history=[
                {
                    "role": message.role,
                    "content": message.content
                }
                for message in request.conversation_history
            ],
        ):

            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"
        }
    )
