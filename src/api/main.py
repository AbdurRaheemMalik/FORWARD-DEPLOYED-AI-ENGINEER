"""
create_app() takes optional db and service objects so tests can pass their own.
initialize_mcp (the lifespan) starts the two MCP servers (complaint, policy) and the agents; TestClient without `with`
skips it, so unit tests never start a subprocess.
"""
import time

from fastapi import FastAPI, Request

from src.data.database_manager import DatabaseManager
from src.agent.mcp_client import initialize_mcp
from src.api.deps import document_actor_headers
from src.api.errors import CORRELATION_HEADER, install_error_handlers, internal_error, new_correlation_id
from src.api.routers import agent, complaints, customers, health, policy
from src.config import get_settings
from src.logging_config import configure_logging, get_logger
from src.services.complaint_service import ComplaintService


def create_app(db=None, service=None, retrieval=None):
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title=settings.app_name, version=settings.version, lifespan=initialize_mcp)
    app.state.db = db or DatabaseManager()          # anything with transaction()
    app.state.service = service or ComplaintService(app.state.db)
    app.state.retrieval = retrieval                 # None: built on first /policy call
    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(customers.router)
    app.include_router(complaints.router)
    app.include_router(policy.router)
    app.include_router(agent.router)
    document_actor_headers(app)

    @app.middleware("http")
    async def correlation_and_logging(request: Request, call_next):
        """Correlation id on every response, and one JSON log line per request.
        Logs ids, codes, path and timing only: never headers, bodies or query strings."""
        incoming = request.headers.get(CORRELATION_HEADER, "")
        request.state.correlation_id = incoming if 1 <= len(incoming) <= 64 else new_correlation_id()
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:   # unexpected: Starlette would answer outside this middleware
            response = internal_error(request, exc)
        response.headers[CORRELATION_HEADER] = request.state.correlation_id

        extra = {"correlation_id": request.state.correlation_id, "method": request.method,
                 "path": request.url.path, "status": response.status_code,
                 "duration_ms": round((time.perf_counter() - start) * 1000, 1)}
        error_code = getattr(request.state, "error_code", None)
        if error_code:
            extra["error_code"] = error_code
        get_logger().info("request", extra=extra)
        return response

    return app


app = create_app()
