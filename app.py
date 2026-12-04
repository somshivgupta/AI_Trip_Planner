from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from dotenv import load_dotenv

from agent.agentic_workflow import GraphBuilder
from langgraph.checkpoint.memory import InMemorySaver
from utils.timing import RequestMetrics, request_metrics
from utils.keycloak_auth import get_current_user, require_roles, get_user_roles
from langchain_core.messages import HumanMessage, SystemMessage

import logging
import time
import uuid
import os

from starlette.types import ASGIApp, Scope, Receive, Send, Message

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Allowed CORS origins — restrict to the Streamlit frontend
# ---------------------------------------------------------------------------

ALLOWED_ORIGINS = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:8501,http://127.0.0.1:8501"
).split(",")


# ---------------------------------------------------------------------------
# Timing middleware
# ---------------------------------------------------------------------------

class TimingMiddleware:

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send
    ):

        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start_time = time.perf_counter()
        request_id = str(uuid.uuid4())

        scope.setdefault("state", {})["request_id"] = request_id

        status_code = None

        async def send_wrapper(message: Message):
            nonlocal status_code

            if message["type"] == "http.response.start":
                status_code = message["status"]

            await send(message)

            if (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
            ):
                total_request_ms = (
                    time.perf_counter() - start_time
                ) * 1000

                logger.info(
                    "event=http_request_finished "
                    "request_id=%s method=%s path=%s "
                    "status_code=%s total_request_ms=%.2f",
                    request_id,
                    scope["method"],
                    scope["path"],
                    status_code,
                    total_request_ms
                )

        await self.app(scope, receive, send_wrapper)


# ---------------------------------------------------------------------------
# Application lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):

    print("Initializing Travel Agent Graph...")

    checkpointer = InMemorySaver()
    graph_builder = GraphBuilder(model_provider="ollama_cloud")

    app.state.system_prompt = graph_builder.system_prompt
    app.state.graph_builder = graph_builder
    app.state.react_app = graph_builder(checkpointer=checkpointer)

    # Simple in-memory usage stats (per-process, resets on restart)
    app.state.query_stats = {
        "total_queries": 0,
        "queries_by_role": {"user": 0, "admin": 0},
    }

    print("Travel Agent Graph initialized successfully!")

    try:
        yield
    finally:
        await app.state.graph_builder.close()
        app.state.react_app = None
        app.state.graph_builder = None
        print("Travel Agent Graph shut down.")


# ---------------------------------------------------------------------------
# App instance
# ---------------------------------------------------------------------------

app = FastAPI(
    title="AI Trip Planner API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(TimingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class QueryRequest(BaseModel):
    question: str
    thread_id: str


# ---------------------------------------------------------------------------
# Health check (public — no auth required)
# ---------------------------------------------------------------------------

@app.get("/health")
async def health_check():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# POST /query  — requires the "user" or "admin" realm role
# ---------------------------------------------------------------------------

@app.post("/query")
async def query_travel_agent(
    query: QueryRequest,
    request: Request,
    current_user: dict = Depends(require_roles("user")),
):
    request_id = request.state.request_id
    username = current_user.get("preferred_username", current_user.get("sub", "unknown"))
    user_roles = get_user_roles(current_user)

    # Track usage stats
    stats = app.state.query_stats
    stats["total_queries"] += 1
    for role in ("user", "admin"):
        if role in user_roles:
            stats["queries_by_role"][role] += 1

    try:
        logger.info(
            "event=query_received request_id=%s thread_id=%s user=%s roles=%s",
            request_id,
            query.thread_id,
            username,
            user_roles,
        )

        react_app = app.state.react_app

        config = {"configurable": {"thread_id": query.thread_id}}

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
                "messages": [HumanMessage(content=query.question)]
            }

        metrics = RequestMetrics(request_id=request_id)
        metrics_token = request_metrics.set(metrics)

        ainvoke_start = time.perf_counter()

        try:
            output = await react_app.ainvoke(messages, config=config)
        finally:
            ainvoke_ms = (time.perf_counter() - ainvoke_start) * 1000

            logger.info(
                "event=graph_ainvoke_finished request_id=%s "
                "thread_id=%s ainvoke_ms=%.2f",
                request_id,
                query.thread_id,
                ainvoke_ms,
            )

            logger.info(
                "event=token_usage_summary request_id=%s "
                "total_input_tokens=%d total_output_tokens=%d total_tokens=%d",
                request_id,
                metrics.total_input_tokens,
                metrics.total_output_tokens,
                metrics.total_tokens,
            )

            request_metrics.reset(metrics_token)

        if isinstance(output, dict) and "messages" in output:
            final_output = output["messages"][-1].content
        else:
            final_output = str(output)

        logger.info(
            "event=query_completed request_id=%s thread_id=%s user=%s",
            request_id,
            query.thread_id,
            username,
        )

        return {"answer": final_output}

    except Exception as e:
        logger.exception(
            "event=query_failed request_id=%s thread_id=%s user=%s",
            request_id,
            query.thread_id,
            username,
        )
        return JSONResponse(
            status_code=500,
            content={"error": str(e)},
        )


# ---------------------------------------------------------------------------
# GET /admin/stats  — requires the "admin" realm role
# ---------------------------------------------------------------------------

@app.get("/admin/stats")
async def get_admin_stats(
    current_user: dict = Depends(require_roles("admin")),
):
    """Returns usage statistics. Only accessible to users with the admin role."""
    username = current_user.get("preferred_username", "unknown")
    logger.info("event=admin_stats_accessed user=%s", username)

    stats = app.state.query_stats
    return {
        "total_queries": stats["total_queries"],
        "queries_by_role": stats["queries_by_role"],
        "requested_by": username,
    }
