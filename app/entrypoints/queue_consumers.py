"""The service's queue consumers: an entry point, like the HTTP routes.

Each queue belongs to the sub-domain it reaches: the indexing queue's guide
events to `ingestion` (`ingestion.preparation`), which sends each prepared job
to the index sync queue (`indexing.index_sync`), and that queue's jobs to the
index's single writer (`indexing.apply.index_writer`). Only this module knows SQS
messages: it hands each handler the message's event, with the event's trace id
set for the handler's logs, and the handler raises to leave a message to be
retried.

Each is an `app.common.sqs_consumer` consumer, entered with `async with` around
the lifespan's `yield`. They share the app's SQS client, so their endpoint comes
from `AppConfig` like every other client's.

A heartbeat keeps a message hidden while its handler runs, however long that
takes, so a slow message is never handed to another consumer meanwhile. On
shutdown each waits up to `SQS_SHUTDOWN_TIMEOUT_SECONDS` for handlers in
flight; uvicorn's graceful shutdown is given longer (`entrypoints.fastapi`).

When metrics are on, each failed message is counted by queue (`MessageFailed`),
each job is timed by index, source and operation from receipt until it is on
the index sync queue (`IndexJobDuration`), and each publish of a batch by the
writer is counted, timed and sized by index and retrieval (`IndexPublished`,
`IndexPublishDuration`, `IndexPublishBatchSize`). The
dimensions are shared with search's, so a dashboard can show each index whole.
"""

import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from app import config as app_config
from app.common import cloudevents, metrics, tracing
from app.common.sqs_consumer import config as consumer_config
from app.common.sqs_consumer import consumer, errors, message
from app.common.sqs_consumer import hooks as consumer_hooks
from app.index import builds, index_schema
from app.indexing import index_sync, jobs, stages
from app.indexing import models as indexing_models
from app.indexing.apply import document_applier, index_writer
from app.indexing.prepare import document_preparer
from app.ingestion import models as ingestion_models
from app.ingestion import preparation
from app.records import chunk_set_store, section_store
from app.records import models as record_models

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client
    from types_boto3_sqs import SQSClient

logger = logging.getLogger(__name__)

FAILED_METRIC = "MessageFailed"
JOB_DURATION_METRIC = "IndexJobDuration"
PUBLISHED_METRIC = "IndexPublished"
PUBLISH_DURATION_METRIC = "IndexPublishDuration"
PUBLISH_BATCH_METRIC = "IndexPublishBatchSize"

PREPARE_CONCURRENCY = 4
"""Messages the preparation worker handles at once: the most one poll returns.

Each makes one S3 call at a time, so this bounds the calls they make together.
"""

INDEXING_QUEUE = "indexing"
"""The indexing queue's `Queue` metric dimension."""

INDEX_SYNC_QUEUE = "index_sync"
"""The index sync queue's `Queue` metric dimension."""

HEARTBEAT = consumer_config.Heartbeat(interval=20, visibility_timeout=60)
"""Extends a message's visibility every 20s to the queues' own 60s."""

INDEX_SYNC_RECEIVE = consumer_config.Receive(max_messages=10)
"""Jobs the writer publishes together: the most one poll returns.

Publishing costs a download and an upload of the whole index, whatever it
changes, so a batch of N jobs costs one publish rather than N.
"""


def indexing_queue(
    config: app_config.AppConfig,
    sqs_client: SQSClient,
    s3_client: S3Client,
    receive: consumer_config.Receive | None = None,
) -> consumer.Consumer[ingestion_models.IndexingEvent]:
    """Consumes the indexing queue; `receive` is overridden by tests."""
    worker = preparation.PreparationWorker(
        preparer_for=_preparer_for(config, s3_client),
        dispatcher=index_sync.SqsApplyDispatcher(
            sqs_client,
            config.search_index_sync_sqs_queue_url,
            config.search_store_s3_bucket,
        ),
        client=s3_client,
        content_bucket=config.managed_docs_s3_bucket,
    )

    handle = measured_handle(worker.handle) if config.enable_metrics else worker.handle

    return consumer.Consumer(
        config.search_indexing_sqs_queue_url,
        _traced(handle),
        deserializer=ingestion_models.loads,
        receive=receive or consumer_config.Receive(max_messages=PREPARE_CONCURRENCY),
        heartbeat=HEARTBEAT,
        shutdown_timeout=config.sqs_shutdown_timeout_seconds,
        hooks=hooks(config, INDEXING_QUEUE),
        client=sqs_client,
    )


def index_sync_queue(
    config: app_config.AppConfig,
    sqs_client: SQSClient,
    s3_client: S3Client,
    index_builds: builds.IndexBuildService,
    receive: consumer_config.Receive | None = None,
) -> consumer.BatchConsumer[indexing_models.IndexSyncEvent]:
    """Consumes the index sync queue a batch at a time; `receive` is for tests.

    The queue is FIFO with every event in one message group, so SQS hands its
    messages to one receiver at a time across all replicas: the index has a
    single writer however many replicas prepare.
    """
    bucket = config.search_store_s3_bucket
    publish_all = document_applier.publisher(config, s3_client, index_builds)
    writer = index_writer.IndexWriter(
        publish_all=(
            measured_publish(publish_all) if config.enable_metrics else publish_all
        ),
        sections=section_store.S3SectionStore(s3_client, bucket),
        chunk_sets=chunk_set_store.S3ChunkSetStore(s3_client, bucket),
    )

    return consumer.BatchConsumer(
        config.search_index_sync_sqs_queue_url,
        _written_by(writer, bucket),
        deserializer=indexing_models.loads,
        receive=receive or INDEX_SYNC_RECEIVE,
        heartbeat=HEARTBEAT,
        shutdown_timeout=config.sqs_shutdown_timeout_seconds,
        hooks=hooks(config, INDEX_SYNC_QUEUE),
        client=sqs_client,
    )


IndexSyncMessage = message.Message[indexing_models.IndexSyncEvent]


class Writer(Protocol):
    async def write(self, batch: Sequence[jobs.WriteJob]) -> list[Exception | None]:
        """What each job raised, in order, or None; raises if nothing was written."""
        ...


def _written_by(
    writer: Writer,
    chunk_set_bucket: str,
) -> Callable[[Sequence[IndexSyncMessage]], Awaitable[None]]:
    """A batch handler that writes the batch's jobs in one publish.

    Only the messages that fail are left to be retried; the rest are
    acknowledged. Their order doesn't matter: the applier refuses a version
    older than one it has seen, or one that was removed, so a retried job can't
    undo a later one. The queue is FIFO for its single receiver, not its order.
    """

    async def handle_batch(items: Sequence[IndexSyncMessage]) -> None:
        readable, failed = _to_jobs(items, chunk_set_bucket)

        if readable:
            outcomes = await writer.write([job for _, job in readable])

            for (item, job), outcome in zip(readable, outcomes, strict=True):
                if outcome is None:
                    _log_written(item.payload, job)
                else:
                    failed[item] = outcome

        if failed:
            raise errors.BatchFailureError(failed)

    return handle_batch


def _to_jobs(
    items: Sequence[IndexSyncMessage],
    chunk_set_bucket: str,
) -> tuple[
    list[tuple[IndexSyncMessage, jobs.WriteJob]],
    dict[message.Message[Any], Exception],
]:
    """Each message's job, and what each message that can't be read raised."""
    readable: list[tuple[IndexSyncMessage, jobs.WriteJob]] = []
    failed: dict[message.Message[Any], Exception] = {}

    for item in items:
        try:
            readable.append((item, item.payload.to_job(chunk_set_bucket)))
        except Exception as error:  # fails only this message
            failed[item] = error

    return readable, failed


def _log_written(event: indexing_models.IndexSyncEvent, job: jobs.WriteJob) -> None:
    logger.info(
        "Wrote %s for %s version %s (trace id %s)",
        type(job).__name__,
        job.document_id,
        job.version_id,
        event.cdprequestid,
    )


def _traced[Event: cloudevents.CloudEvent](
    handle: Callable[[Event], Awaitable[None]],
) -> Callable[[message.Message[Event]], Awaitable[None]]:
    """A message handler that runs `handle` under the event's trace id."""

    async def handle_message(item: message.Message[Event]) -> None:
        event = item.payload
        token = tracing.ctx_trace_id.set(event.cdprequestid or item.message_id)

        try:
            await handle(event)
        finally:
            tracing.ctx_trace_id.reset(token)

    return handle_message


def measured_handle(
    handle: Callable[[ingestion_models.IndexingEvent], Awaitable[None]],
) -> Callable[[ingestion_models.IndexingEvent], Awaitable[None]]:
    """`handle`, timing the job each event asks for.

    An event that fails is not timed; `hooks` counts it as failed. An ignored
    event asks for no job, so it is not timed either.
    """

    async def handle_measured(event: ingestion_models.IndexingEvent) -> None:
        started = time.perf_counter()

        await handle(event)

        operation = _operation(event)

        if operation is None:
            return

        elapsed = (time.perf_counter() - started) * 1000
        await metrics.millis(
            JOB_DURATION_METRIC,
            elapsed,
            {
                "Index": index_schema.INDEX,
                "Source": record_models.SourceType.GUIDE,
                "Operation": operation,
            },
        )

    return handle_measured


def _operation(event: ingestion_models.IndexingEvent) -> str | None:
    """What the event asks of the index; guide events are always about guides."""
    match event:
        case ingestion_models.GuideVersionPublishedV1():
            return "index"
        case ingestion_models.GuideVersionDeletedV1():
            return "remove"
        case _:
            return None


def measured_publish(
    publish_all: document_applier.PublishAll,
) -> document_applier.PublishAll:
    """`publish_all`, counting, timing and sizing each batch it publishes.

    `Changed` says whether the batch made a new build. A batch that fails fails
    every message in it, which `hooks` counts.
    """

    async def publish_measured(
        batch: Sequence[jobs.WriteJob],
    ) -> document_applier.Published:
        started = time.perf_counter()

        published = await publish_all(batch)

        elapsed = (time.perf_counter() - started) * 1000
        index = {"Index": index_schema.INDEX, "Retrieval": index_schema.RETRIEVAL}
        changed = "true" if published.build_id is not None else "false"
        await metrics.counter(
            PUBLISHED_METRIC, dimensions={**index, "Changed": changed}
        )
        await metrics.millis(PUBLISH_DURATION_METRIC, elapsed, index)
        await metrics.gauge(PUBLISH_BATCH_METRIC, len(batch), index)

        return published

    return publish_measured


def hooks(config: app_config.AppConfig, queue: str) -> consumer_hooks.Hooks:
    """Counts each failed message by `queue`, when metrics are on.

    The consumer logs a failure itself only when no hook is installed, so the
    hook logs it too.
    """
    if not config.enable_metrics:
        return consumer_hooks.Hooks()

    async def count_failure(
        error: Exception, failed: Sequence[message.Message[Any]]
    ) -> None:
        logger.error(
            "sqs handler failed for %s",
            ", ".join(item.message_id for item in failed),
            exc_info=error,
        )
        await metrics.counter(FAILED_METRIC, len(failed), {"Queue": queue})

    return consumer_hooks.Hooks(on_processing_error=count_failure)


def _preparer_for(
    config: app_config.AppConfig,
    client: S3Client,
) -> Callable[[preparation.Readers], stages.Preparer]:
    def preparer_for(readers: preparation.Readers) -> stages.Preparer:
        return document_preparer.from_config(config, client, readers)

    return preparer_for
