"""CloudWatch metrics for CDP, in the Embedded Metric Format.

The same calls as the UI's `@defra/cdp-metrics`: `counter`, `millis`, `gauge` and
`timer`, each with optional dimensions. An entry point calls `configure` once;
until then, and when it is off, every call does nothing. Sending never raises, and
the caller never waits for it.

Each metric is queued for one background thread to send, so a slow or stuck
CloudWatch agent (the library's socket has no timeout) cannot hold up a request, a
queue message or the threads `asyncio.to_thread` shares with the rest of the
service. While the queue is full, metrics are dropped; any still queued when the
process exits are lost.

Dimensions must have few values: never a term, user, guide, file or session id.
"""

import contextlib
import logging
import queue
import threading
import time
from collections.abc import AsyncIterator, Mapping

from aws_embedded_metrics import storage_resolution
from aws_embedded_metrics.logger import metrics_logger as emf_logger
from aws_embedded_metrics.logger import metrics_logger_factory

logger = logging.getLogger(__name__)

# CloudWatch units.
COUNT = "Count"
MILLISECONDS = "Milliseconds"
NONE = "None"

_BACKLOG = 1000
"""The most metrics waiting to be sent; beyond it, new ones are dropped."""

_pending: queue.Queue[tuple[str, emf_logger.MetricsLogger]] = queue.Queue(
    maxsize=_BACKLOG
)
_sender: threading.Thread | None = None
_sender_lock = threading.Lock()
_enabled = False


def configure(*, enabled: bool) -> None:
    """Turn sending on or off; only entry points call this."""
    global _enabled  # noqa: PLW0603

    _enabled = enabled


async def counter(
    name: str, value: float = 1, dimensions: Mapping[str, str] | None = None
) -> None:
    """Count `value` occurrences of `name`."""
    _emit(name, value, COUNT, dimensions)


async def millis(
    name: str, value: float, dimensions: Mapping[str, str] | None = None
) -> None:
    """Record a duration of `value` milliseconds."""
    _emit(name, value, MILLISECONDS, dimensions)


async def gauge(
    name: str, value: float, dimensions: Mapping[str, str] | None = None
) -> None:
    """Record `value` as it is now, with no unit."""
    _emit(name, value, NONE, dimensions)


@contextlib.asynccontextmanager
async def timer(
    name: str, dimensions: Mapping[str, str] | None = None
) -> AsyncIterator[None]:
    """Time the block in milliseconds, whether it finishes or raises."""
    started = time.perf_counter()

    try:
        yield
    finally:
        await millis(name, (time.perf_counter() - started) * 1000, dimensions)


def _emit(
    name: str, value: float, unit: str, dimensions: Mapping[str, str] | None
) -> None:
    """Build one metric with only the given dimensions, not the library's
    defaults, and queue it for the sender. Building does no I/O."""
    if not _enabled:
        return

    try:
        metrics_logger = metrics_logger_factory.create_metrics_logger()

        metrics_logger.set_dimensions(dict(dimensions or {}))
        metrics_logger.put_metric(
            name, value, unit, storage_resolution.StorageResolution.STANDARD
        )
    except Exception:
        logger.warning("Could not send metric %s", name, exc_info=True)

        return

    _start_sender()

    try:
        _pending.put_nowait((name, metrics_logger))
    except queue.Full:
        logger.warning("Dropped metric %s: too many waiting to be sent", name)


def _start_sender() -> None:
    """Start the one sender for the process, on first use."""
    global _sender  # noqa: PLW0603

    with _sender_lock:
        if _sender is None:
            # A daemon, so a send stuck on the agent cannot hold up the process exiting.
            _sender = threading.Thread(
                target=_send_forever, name="metrics-sender", daemon=True
            )
            _sender.start()


def _send_forever() -> None:
    while True:
        name, metrics_logger = _pending.get()

        try:
            metrics_logger.flush_sync()
        except Exception:
            logger.warning("Could not send metric %s", name, exc_info=True)
        finally:
            _pending.task_done()
