"""
main.py — AI Trip Planner & Analytics Portal FastAPI backend.

Protected endpoints:
  POST /api/trip/plan             → USER, ADMIN (Travel itinerary planning via LangGraph agent)
  GET  /api/data                  → VIEWER, ANALYST, ADMIN, USER
  POST /api/reports/generate      → ANALYST, ADMIN
  DELETE /api/admin/system/reset  → ADMIN only
"""

import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from dotenv import load_dotenv

from auth import User, get_current_user, require_role
from agent.agentic_workflow import GraphBuilder
from langgraph.checkpoint.memory import InMemorySaver
from langchain_core.messages import HumanMessage

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

ALLOWED_ORIGINS: list[str] = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:8501,http://127.0.0.1:8501",
).split(",")


# ---------------------------------------------------------------------------
# Application Lifespan — Initialize LangGraph Travel Agent
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting up FastAPI Backend...")
    logger.info("Initializing Travel Agent Graph (Groq / Ollama)...")

    checkpointer = InMemorySaver()
    graph_builder = GraphBuilder(model_provider="groq")

    app.state.system_prompt = graph_builder.system_prompt
    app.state.graph_builder = graph_builder
    app.state.react_app = graph_builder(checkpointer=checkpointer)

    logger.info("Travel Agent Graph initialized successfully!")

    yield

    logger.info("Shutting down Travel Agent Graph...")
    if hasattr(app.state, "graph_builder") and app.state.graph_builder:
        await app.state.graph_builder.close()
    logger.info("FastAPI Backend shut down completed.")


app = FastAPI(
    title="AI Trip Planner API",
    version="1.0.0",
    description="Keycloak-secured Travel Planner and Analytics API.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class TripQueryRequest(BaseModel):
    question: str
    thread_id: str


class ReportRequest(BaseModel):
    report_type: str
    date_from: str
    date_to: str
    filters: dict = {}


class ReportResponse(BaseModel):
    report_id: str
    status: str
    requested_by: str
    report_type: str


# ---------------------------------------------------------------------------
# Public health check
# ---------------------------------------------------------------------------

@app.get("/health", tags=["System"])
async def health():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# POST /api/trip/plan — USER, ADMIN (AI Itinerary Planning)
# ---------------------------------------------------------------------------

@app.post("/api/trip/plan", tags=["Trip Planner"])
async def plan_trip(
    query: TripQueryRequest,
    current_user: User = Depends(require_role(["USER", "ADMIN"])),
):
    """
    Plan a travel itinerary based on the user's prompt.
    Accessible to users with the USER or ADMIN role.
    """
    logger.info(
        "POST /api/trip/plan  user=%s (roles=%s) thread_id=%s question='%s'",
        current_user.username,
        current_user.roles,
        query.thread_id,
        query.question,
    )

    react_app = app.state.react_app

    # Scope conversation thread by user_id so threads are private per user
    config = {
        "configurable": {
            "thread_id": f"{current_user.user_id}:{query.thread_id}"
        }
    }

    current_state = react_app.get_state(config)
    existing_messages = current_state.values.get("messages", [])

    if not existing_messages:
        messages = {
            "messages": [
                app.state.system_prompt,
                HumanMessage(content=query.question),
            ]
        }
    else:
        messages = {
            "messages": [
                HumanMessage(content=query.question)
            ]
        }

    try:
        output = await react_app.ainvoke(messages, config=config)

        if isinstance(output, dict) and "messages" in output:
            final_output = output["messages"][-1].content
        else:
            final_output = str(output)

        return {
            "answer": final_output,
            "thread_id": query.thread_id,
            "planned_by": current_user.username,
        }

    except Exception as e:
        logger.exception("Trip planning execution failed: %s", e)
        return JSONResponse(
            status_code=500,
            content={"detail": f"Failed to generate travel plan: {str(e)}"},
        )


# ---------------------------------------------------------------------------
# GET /api/data — VIEWER, ANALYST, ADMIN, USER
# ---------------------------------------------------------------------------

@app.get("/api/data", tags=["Data"])
async def get_data(
    current_user: User = Depends(require_role(["VIEWER", "ANALYST", "ADMIN", "USER"])),
):
    """
    Returns application overview metrics.
    """
    logger.info("GET /api/data accessed by %s", current_user.username)

    return {
        "requested_by": current_user.username,
        "roles": current_user.roles,
        "data": [
            {"id": 1, "metric": "planned_trips", "value": 1420, "date": "2026-11-27"},
            {"id": 2, "metric": "destinations_searched", "value": 389, "date": "2026-11-27"},
            {"id": 3, "metric": "active_users", "value": 85, "date": "2026-11-27"},
        ],
    }


# ---------------------------------------------------------------------------
# POST /api/reports/generate — ANALYST, ADMIN
# ---------------------------------------------------------------------------

@app.post("/api/reports/generate", response_model=ReportResponse, tags=["Reports"])
async def generate_report(
    body: ReportRequest,
    current_user: User = Depends(require_role(["ANALYST", "ADMIN"])),
):
    report_id = str(uuid.uuid4())
    logger.info("POST /api/reports/generate report_id=%s user=%s", report_id, current_user.username)

    return ReportResponse(
        report_id=report_id,
        status="queued",
        requested_by=current_user.username,
        report_type=body.report_type,
    )


# ---------------------------------------------------------------------------
# DELETE /api/admin/system/reset — ADMIN only
# ---------------------------------------------------------------------------

@app.delete("/api/admin/system/reset", tags=["Admin"])
async def system_reset(
    current_user: User = Depends(require_role(["ADMIN"])),
):
    logger.warning("DELETE /api/admin/system/reset initiated by %s", current_user.username)
    return {
        "status": "reset_initiated",
        "initiated_by": current_user.username,
        "message": "System reset has been queued.",
    }
