"""Sets the request's trace id and summary (`common.tracing`) for logs."""

import fastapi
from starlette import types
from starlette.middleware import base

from app.common import redaction, tracing


class TraceIdMiddleware(base.BaseHTTPMiddleware):
    """Keeps the trace id from the `header` request header for the request."""

    def __init__(self, app: types.ASGIApp, header: str) -> None:
        super().__init__(app)
        self._header = header

    async def dispatch(
        self, request: fastapi.Request, call_next: base.RequestResponseEndpoint
    ) -> fastapi.Response:
        req_trace_id = request.headers.get(self._header, None)
        if req_trace_id:
            tracing.ctx_trace_id.set(req_trace_id)

        tracing.ctx_request.set(
            {
                "url": redaction.redact_query(str(request.url)),
                "method": request.method,
            }
        )

        response: fastapi.Response = await call_next(request)
        tracing.ctx_response.set({"status_code": response.status_code})
        return response
