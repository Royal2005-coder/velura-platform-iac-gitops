"""Support chat API for card fraud platform."""
import os
import logging
from typing import List

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

COORDINATOR_URL = os.getenv("COORDINATOR_URL", "http://coordinator.aiops-agents.svc.cluster.local:8080")

app = FastAPI(title="Velura Fraud Support Chat", version="1.0.0")


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    session_id: str
    messages: List[Message]


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    sources: List[str] = []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{COORDINATOR_URL}/process",
                json={"session_id": req.session_id, "messages": [m.dict() for m in req.messages]},
            )
            resp.raise_for_status()
            data = resp.json()
        return ChatResponse(
            session_id=req.session_id,
            reply=data.get("reply", "I could not answer that right now."),
            sources=data.get("sources", []),
        )
    except Exception as e:
        logger.exception("Chat request failed")
        raise HTTPException(status_code=500, detail=str(e))
