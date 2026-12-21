"""Support chat API for the card-fraud-platform project (#1).

Public-facing entry point for support staff. Relays chat requests to the
coordinator agent, including the token-by-token SSE stream
(meta / sources / reasoning / content / error / done / [DONE]).

Endpoints
---------
GET  /health            liveness/readiness probe
POST /v1/chat           blocking JSON reply {"session_id", "reply", "reasoning", "sources", "intent", "model"}
POST /v1/chat/stream    Server-Sent Events pass-through from the coordinator
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
logger = logging.getLogger("velura.support-chat")

COORDINATOR_URL = os.getenv(
    "COORDINATOR_URL", "http://coordinator.aiops-agents.svc.cluster.local:8080"
).rstrip("/")

app = FastAPI(title="Velura Fraud Support Chat", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ALLOW_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


class Message(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    session_id: str = "anonymous"
    messages: list[Message] = []


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    reasoning: str = ""
    sources: list[str] = []
    intent: str = "general"
    model: str = ""


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "coordinator": COORDINATOR_URL}


@app.on_event("startup")
async def _startup() -> None:
    logger.info("support-chat started; coordinator=%s", COORDINATOR_URL)


@app.post("/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    payload = {"session_id": req.session_id, "messages": [m.model_dump() for m in req.messages]}
    try:
        async with httpx.AsyncClient(timeout=320.0) as client:
            resp = await client.post(f"{COORDINATOR_URL}/process", json=payload)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
    except Exception as e:
        logger.exception("Chat request failed")
        raise HTTPException(status_code=502, detail=str(e)) from e
    return ChatResponse(
        session_id=req.session_id,
        reply=data.get("reply") or "I could not answer that right now.",
        reasoning=data.get("reasoning", "") or "",
        sources=data.get("sources", []) or [],
        intent=data.get("intent", "general") or "general",
        model=data.get("model", "") or "",
    )


@app.post("/v1/chat/stream")
async def chat_stream(req: ChatRequest) -> StreamingResponse:
    payload = {"session_id": req.session_id, "messages": [m.model_dump() for m in req.messages]}

    async def relay() -> AsyncIterator[bytes]:
        try:
            timeout = httpx.Timeout(connect=5.0, read=320.0, write=30.0, pool=5.0)
            async with (
                httpx.AsyncClient(timeout=timeout) as client,
                client.stream("POST", f"{COORDINATOR_URL}/process/stream", json=payload) as resp,
            ):
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:500]
                    yield f"data: {json.dumps({'type': 'error', 'message': f'coordinator HTTP {resp.status_code}: {body}'})}\n\n".encode()
                    yield b"data: [DONE]\n\n"
                    return
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except Exception as e:
            logger.exception("Stream relay failed")
            yield f"data: {json.dumps({'type': 'error', 'message': f'relay error: {e}'})}\n\n".encode()
            yield b"data: [DONE]\n\n"

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
