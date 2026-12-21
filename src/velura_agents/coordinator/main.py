"""Agent coordinator - routes support questions to data or knowledge agents."""
import os
import logging
from typing import List

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

logger = logging.getLogger(__name__)

DATA_AGENT_URL = os.getenv("DATA_AGENT_URL", "http://data-agent.aiops-agents.svc.cluster.local:8080")
MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "http://velura-readonly-mcp.aiops-agents.svc.cluster.local:8090")

app = FastAPI(title="Velura Agent Coordinator", version="1.0.0")


class Message(BaseModel):
    role: str
    content: str


class CoordinatorRequest(BaseModel):
    session_id: str
    messages: List[Message]


class CoordinatorResponse(BaseModel):
    reply: str
    sources: List[str]


def classify_intent(last_message: str) -> str:
    text = last_message.lower()
    if any(k in text for k in ["transaction", "score", "fraud", "risk", "authorization", "alert"]):
        return "data_query"
    if any(k in text for k in ["policy", "procedure", "how to", "dispute", "chargeback", "compliance"]):
        return "knowledge"
    return "general"


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/process", response_model=CoordinatorResponse)
async def process(req: CoordinatorRequest):
    last_msg = req.messages[-1].content if req.messages else ""
    intent = classify_intent(last_msg)
    logger.info("Session %s intent=%s", req.session_id, intent)

    if intent == "data_query":
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{DATA_AGENT_URL}/query",
                    json={"question": last_msg, "session_id": req.session_id},
                )
                resp.raise_for_status()
                data = resp.json()
            return CoordinatorResponse(reply=data.get("answer", ""), sources=data.get("sources", []))
        except Exception as e:
            logger.exception("Data agent call failed")
            return CoordinatorResponse(reply=f"Data agent error: {e}", sources=[])

    if intent == "knowledge":
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(f"{MCP_SERVER_URL}/search", json={"query": last_msg})
                resp.raise_for_status()
                data = resp.json()
            return CoordinatorResponse(reply=data.get("answer", ""), sources=data.get("sources", []))
        except Exception as e:
            logger.exception("MCP server call failed")
            return CoordinatorResponse(reply=f"Knowledge tool error: {e}", sources=[])

    return CoordinatorResponse(
        reply="I can help with transaction lookups or card-fraud policies. What would you like to know?",
        sources=[],
    )
