"""The request's trace id and summary, kept for logs and outgoing calls.

`entrypoints.http.middleware.TraceIdMiddleware` sets them for each request.
"""

import contextvars
from typing import Any

ctx_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id")
ctx_request: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "request", default=None
)
ctx_response: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "response", default=None
)
