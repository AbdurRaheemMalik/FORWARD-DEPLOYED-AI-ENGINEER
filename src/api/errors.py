"""Error responses (Exercise 3.2.1, extended in 3.2.2, completed in 3.3.2).

Every error uses the contract v2.2.0 body, and nothing else:
    {"error": {"code", "message", "correlation_id", "retryable", ["details"]}}

| HTTP | code                   | handler                    |
|------|------------------------|----------------------------|
| 401  | UNAUTHENTICATED        | api_error (deps.get_actor) |
| 403  | FORBIDDEN_ROLE         | domain_error               |
| 404  | NOT_FOUND              | domain_error / http_error  |
| 405  | METHOD_NOT_ALLOWED     | http_error                 |
| 409  | INVALID_TRANSITION     | domain_error               |
| 409  | APPROVAL_REQUIRED      | domain_error               |
| 409  | ACCOUNT_ACTION_REFUSED | domain_error (not in contract: agent account tools) |
| 422  | VALIDATION_ERROR       | validation_error           |
| 503  | DEPENDENCY_UNAVAILABLE | database_unavailable       |
| 503  | DEPENDENCY_UNAVAILABLE | retrieval_unavailable      |
| 503  | DEPENDENCY_UNAVAILABLE | ai_api_unavailable         |
| 503  | DEPENDENCY_UNAVAILABLE | mcp_server_unavailable     |
| 500  | INTERNAL_ERROR         | internal_error             |

No message ever contains str(exc), a stack trace or SQL.
"""
import uuid

import anyio
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langchain_google_genai._common import GoogleGenerativeAIError
from mcp.shared.exceptions import McpError
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.domain.errors import DomainError
from src.logging_config import get_logger
from src.rag.retrieval_service import VectorStoreUnavailable

CORRELATION_HEADER = "X-Correlation-Id"
INTERNAL_MESSAGE = "Unexpected error. Quote the correlation ID when reporting it."
HTTP_CODES = {404: ("NOT_FOUND", "Resource not found."),
              405: ("METHOD_NOT_ALLOWED", "Method not allowed on this path.")}


class ApiError(Exception):
    """Raised by API dependencies (for example missing actor headers)."""

    def __init__(self, http_status, code, message):
        super().__init__(message)
        self.http_status, self.code, self.message = http_status, code, message


def new_correlation_id():
    return f"corr-{uuid.uuid4().hex[:12]}"


def correlation_id_for(request: Request):
    """The id the middleware stored; made here if the middleware did not run."""
    if not getattr(request.state, "correlation_id", None):
        request.state.correlation_id = new_correlation_id()
    return request.state.correlation_id


def error_response(request: Request, http_status, code, message, retryable=False, details=None):
    correlation_id = correlation_id_for(request)
    request.state.error_code = code            # the middleware logs it
    error = {"code": code, "message": message, "correlation_id": correlation_id,
             "retryable": retryable}
    if details:
        error["details"] = details
    return JSONResponse(status_code=http_status, content={"error": error},
                        headers={CORRELATION_HEADER: correlation_id})


def field_name(err):
    """The request field a validation error is about. Invalid JSON names the whole body."""
    if err["type"] == "json_invalid":
        return "body"
    return ".".join(str(p) for p in err["loc"] if p not in ("body", "path", "header")) or "body"


def internal_error(request: Request, exc: Exception):
    """500 with the fixed message. Only the exception TYPE is logged, never its text."""
    get_logger().error(f"unhandled_exception {type(exc).__name__}", extra={
        "correlation_id": correlation_id_for(request), "error_code": "INTERNAL_ERROR"})
    return error_response(request, 500, "INTERNAL_ERROR", INTERNAL_MESSAGE)


def install_error_handlers(app):
    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        return error_response(request, exc.http_status, exc.code, exc.message, exc.retryable,
                              details=exc.details)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return error_response(request, exc.http_status, exc.code, exc.message)

    @app.exception_handler(OperationalError)
    async def database_unavailable(request: Request, exc: OperationalError):
        # SQLAlchemy wraps the driver's error (SQLite or psycopg) in OperationalError.
        return error_response(request, 503, "DEPENDENCY_UNAVAILABLE",
                              "Complaint database unavailable.", retryable=True)

    @app.exception_handler(VectorStoreUnavailable)
    async def retrieval_unavailable(request: Request, exc: VectorStoreUnavailable):
        # AC-19: the message names the store.
        return error_response(request, 503, "DEPENDENCY_UNAVAILABLE",
                              "Policy retrieval store unavailable.", retryable=True)

    @app.exception_handler(GoogleGenerativeAIError)
    async def ai_api_unavailable(request: Request, exc: GoogleGenerativeAIError):
        # The agent's chat model (Gemini) failed: unreachable, bad key or rejected request.
        return error_response(request, 503, "DEPENDENCY_UNAVAILABLE", "AI API unavailable.",
                              retryable=True)

    # An MCP server stopped while the app was running: McpError ("Connection closed") for a
    # call in progress, ClosedResourceError/BrokenResourceError for a call sent afterwards.
    for mcp_failure in (McpError, anyio.ClosedResourceError, anyio.BrokenResourceError):
        @app.exception_handler(mcp_failure)
        async def mcp_server_unavailable(request: Request, exc: Exception):
            return error_response(request, 503, "DEPENDENCY_UNAVAILABLE",
                                  "Agent tools (MCP server) unavailable.", retryable=True)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = [{"field": field_name(err), "issue": err["msg"]} for err in exc.errors()]
        return error_response(request, 422, "VALIDATION_ERROR", "Request failed validation.",
                              details=details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        code, message = HTTP_CODES.get(exc.status_code, ("INTERNAL_ERROR", INTERNAL_MESSAGE))
        status = exc.status_code if exc.status_code in HTTP_CODES else 500
        return error_response(request, status, code, message)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # Starlette runs this outside the middleware; the middleware catches first
        # (see main.py), so this is the backstop.
        return internal_error(request, exc)
