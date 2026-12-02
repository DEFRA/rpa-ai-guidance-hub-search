"""Times every HTTP request by route, so no route has to know about metrics."""

import time
from collections.abc import Collection

from starlette import types

from app.common import metrics

DURATION_METRIC = "RequestDuration"


class RequestDurationMiddleware:
    """Sends `RequestDuration` by `Route` (its path template) and `Method`.

    The time is sent once the response is complete, so the caller never waits for
    it. A request no route matched is not sent, as its path has no few values.
    """

    def __init__(self, app: types.ASGIApp, skip: Collection[str] = ()) -> None:
        self._app = app
        self._skip = frozenset(skip)

    async def __call__(
        self, scope: types.Scope, receive: types.Receive, send: types.Send
    ) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)

            return

        started = time.perf_counter()

        async def send_then_time(message: types.Message) -> None:
            await send(message)

            if message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                await self._send(scope, started)

        await self._app(scope, receive, send_then_time)

    async def _send(self, scope: types.Scope, started: float) -> None:
        route = scope.get("route")

        if route is None or route.path in self._skip:
            return

        await metrics.millis(
            DURATION_METRIC,
            (time.perf_counter() - started) * 1000,
            {"Route": route.path, "Method": scope["method"]},
        )
