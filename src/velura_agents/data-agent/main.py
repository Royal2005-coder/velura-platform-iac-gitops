"""Data agent - answers questions using Trino, MLflow and the scoring API."""
import os
import logging
from typing import List

import httpx
import pandas as pd
import trino
from fastapi import FastAPI
from pydantic import BaseModel

logger = logging.getLogger(__name__)

SCORING_API_URL = os.getenv("SCORING_API_URL", "http://scoring-api.risk-hotpath.svc.cluster.local:8000")
MLFLOW_URL = os.getenv("MLFLOW_URL", "http://mlflow.data-platform.svc.cluster.local:5000")
TRINO_HOST = os.getenv("TRINO_HOST", "trino.data-platform.svc.cluster.local")
TRINO_PORT = int(os.getenv("TRINO_PORT", "8080"))

app = FastAPI(title="Velura Data Agent", version="1.0.0")


def trino_conn():
    return trino.dbapi.connect(host=TRINO_HOST, port=TRINO_PORT, user="data-agent")


class QueryRequest(BaseModel):
    question: str
    session_id: str


class QueryResponse(BaseModel):
    answer: str
    sources: List[str]


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/query", response_model=QueryResponse)
async def query(req: QueryRequest):
    q = req.question.lower()

    if "transaction" in q or "recent" in q:
        with trino_conn() as conn:
            df = pd.read_sql(
                "SELECT transaction_id, amount_vnd, channel, currency, auth_method, txn_ts "
                "FROM lakehouse.card_fraud.core_banking_transactions LIMIT 10",
                conn,
            )
        return QueryResponse(answer=f"Recent transactions:\n{df.to_markdown(index=False)}", sources=["lakehouse.card_fraud"])

    if "score" in q or "fraud score" in q:
        payload = {
            "card_id": "card_001",
            "amount_vnd": 1500000,
            "channel": "ecom",
            "currency": "VND",
            "auth_method": "3ds_otp",
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(f"{SCORING_API_URL}/score", json=payload)
                resp.raise_for_status()
                data = resp.json()
            return QueryResponse(
                answer=f"Sample fraud score: {data.get('fraud_score')} (is_fraud={data.get('is_fraud')})",
                sources=["scoring-api"],
            )
        except Exception as e:
            logger.exception("Scoring call failed")
            return QueryResponse(answer=f"Could not reach scoring API: {e}", sources=[])

    if "model" in q or "mlflow" in q:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{MLFLOW_URL}/api/2.0/mlflow/experiments/list")
                resp.raise_for_status()
                data = resp.json()
            experiments = [e["name"] for e in data.get("experiments", [])]
            return QueryResponse(answer=f"MLflow experiments: {', '.join(experiments)}", sources=["mlflow"])
        except Exception as e:
            return QueryResponse(answer=f"Could not reach MLflow: {e}", sources=[])

    with trino_conn() as conn:
        result = pd.read_sql(
            "SELECT COUNT(*) AS cnt FROM lakehouse.card_fraud.core_banking_transactions", conn
        ).iloc[0]["cnt"]
    return QueryResponse(answer=f"The lakehouse currently holds {result} transactions.", sources=["lakehouse.card_fraud"])
