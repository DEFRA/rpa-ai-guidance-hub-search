"""The one applier: writes a prepared version's staged chunks to the index.

It reads only the chunk set the `ApplyJob` names, so it never needs a source,
the sectioning or a chunking strategy. It refuses chunks made by a strategy
other than the one the index schema holds (`index_schema.CHUNK_STRATEGY`).
Wiring lives in `from_config`.

It never lets an older version replace a newer one (by UUIDv7 order), nor
bring back a version that was removed. The index remembers the latest version
it has applied or removed, even once no content is left, so a delayed or
retried apply can't undo a newer version or a deletion. Every check reads the
same copy of the index it changes.

`publish_all` applies or removes a batch of jobs against the shared index:

1. download the active build into a temporary directory
2. apply each job's staged chunks there, or remove its version, in order
3. if that changed the index, upload the result as a new build and make it active

so a batch costs one download and one upload, however many jobs it holds. A job
that fails in step 2 before writing (nothing staged, the wrong chunks, a failed
read) fails alone; the rest of the batch is still published. A failed write
fails the whole batch and publishes nothing, because Tantivy may have committed
some of it, and the jobs' callers retry. `publish` is a batch of one.
"""

import dataclasses
import logging
import pathlib
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

from app import config as app_config
from app.common import log_events, mongo
from app.internal_guidance.index import builds, chunk_index, index_schema, tantivy_index
from app.internal_guidance.indexing import jobs
from app.internal_guidance.records import chunk_set_store, chunk_sets, ids

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client

logger = logging.getLogger(__name__)


class ChunkSetNotFoundError(LookupError):
    """Nothing is staged under the job's key."""


class ChunkSetMismatchError(ValueError):
    """The staged chunks aren't what the job, or the index, expects."""


class IndexWriteError(RuntimeError):
    """Writing to the index failed, and may have changed it in part."""


class DocumentApplier:
    """Implements `stages.Applier`."""

    def __init__(
        self,
        chunk_sets: chunk_set_store.ChunkSetStore,
        writer: chunk_index.ChunkWriter,
        strategy: str = index_schema.CHUNK_STRATEGY,
    ) -> None:
        self._chunk_sets = chunk_sets
        self._writer = writer
        self._strategy = strategy

    async def apply(self, job: jobs.ApplyJob) -> bool:
        """Idempotent: applying the same job again leaves the same entries.

        Skips a version older than the one indexed, so a late request can't
        undo a newer one. It does that before reading the staged chunks, which a
        removal deletes: retrying a removed version's apply succeeds, whatever
        is left staged.
        """
        if job.strategy != self._strategy:
            msg = f"this index holds {self._strategy!r} chunks, not {job.strategy!r}"
            raise ChunkSetMismatchError(msg)

        latest = await self._writer.latest_version(job.document_id)

        if latest is not None and await self._is_superseded(job, latest):
            logger.info(
                "Skipped superseded version",
                extra=log_events.event(
                    "version_skipped",
                    document_id=job.document_id,
                    version_id=job.version_id,
                    status=job.status,
                    latest_version_id=latest,
                ),
            )
            return False

        staged = await self._chunk_sets.get(job.chunk_set_key)

        if staged is None:
            msg = f"no chunk set staged at {job.chunk_set_key}"
            raise ChunkSetNotFoundError(msg)

        header = staged.header

        if not _is_jobs(staged, job):
            msg = f"the chunk set at {job.chunk_set_key} is not the job's"
            raise ChunkSetMismatchError(msg)

        try:
            await self._writer.replace_document(header, staged.chunks)
        except Exception as error:
            raise IndexWriteError(job.document_id, job.version_id) from error

        logger.info(
            "Applied version",
            extra=log_events.event(
                "version_applied",
                document_id=job.document_id,
                version_id=job.version_id,
                status=job.status,
                chunks=len(staged.chunks),
                strategy=job.strategy,
            ),
        )
        return True

    async def remove(self, job: jobs.RemoveJob) -> bool:
        """Idempotent: removing again, or an older version, changes nothing.

        A version not yet indexed is still recorded, so its apply arriving
        later is refused.
        """
        latest = await self._writer.latest_version(job.document_id)

        if latest is not None and await self._is_superseded(job, latest):
            logger.info(
                "Skipped removal of superseded version",
                extra=log_events.event(
                    "version_removal_skipped",
                    document_id=job.document_id,
                    version_id=job.version_id,
                    latest_version_id=latest,
                ),
            )
            return False

        try:
            await self._writer.remove_version(job.document_id, job.version_id)
        except Exception as error:
            raise IndexWriteError(job.document_id, job.version_id) from error

        logger.info(
            "Removed version",
            extra=log_events.event(
                "version_removed",
                document_id=job.document_id,
                version_id=job.version_id,
            ),
        )
        return True

    async def _is_superseded(
        self,
        job: jobs.ApplyJob | jobs.RemoveJob,
        latest: ids.VersionId,
    ) -> bool:
        """Older than the latest, or the latest itself with its content gone."""
        if ids.is_older(job.version_id, latest):
            return True

        return (
            job.version_id == latest
            and await self._writer.indexed_version(job.document_id) != latest
        )


def _is_jobs(staged: chunk_sets.ChunkSet, job: jobs.ApplyJob) -> bool:
    header = staged.header

    return (header.document_id, header.version_id, header.status, staged.strategy) == (
        job.document_id,
        job.version_id,
        job.status,
        job.strategy,
    )


@dataclasses.dataclass(frozen=True)
class Published:
    """What publishing a batch did.

    `build_id` is the new active build, or `None` when the batch left the index
    unchanged and nothing was uploaded. `errors` holds, for each job in order,
    what it raised, or `None` when it was applied, removed or skipped.
    """

    build_id: builds.BuildId | None
    errors: tuple[Exception | None, ...]
    changed: tuple[bool, ...] = ()


PublishAll = Callable[[Sequence[jobs.WriteJob]], Awaitable[Published]]


async def publish_all(
    batch: Sequence[jobs.WriteJob],
    index_builds: builds.IndexBuildService,
    applier_for: Callable[[pathlib.Path], DocumentApplier],
) -> Published:
    """Applies or removes each job against the active build, then publishes once.

    Raises, failing the whole batch, if the active build can't be loaded, a
    write fails (`IndexWriteError`), or the new build can't be published:
    `builds.LostSwapError` if another build became active meanwhile.
    """
    # Tantivy can still be touching files as the directory is removed. A failed
    # cleanup of scratch space must not replace the error that got us here.
    with tempfile.TemporaryDirectory(
        prefix="search-index-",
        ignore_cleanup_errors=True,
    ) as work:
        directory = pathlib.Path(work)
        base = await index_builds.load(directory)
        applier = applier_for(directory)
        changed = False
        errors: list[Exception | None] = []
        each_changed: list[bool] = []

        for job in batch:
            try:
                did_change = await _write(applier, job)
            except IndexWriteError:
                raise
            except Exception as error:  # raised to the job's caller
                errors.append(error)
                each_changed.append(False)
            else:
                errors.append(None)
                each_changed.append(did_change)
                changed = did_change or changed

        build_id = await index_builds.publish(directory, base) if changed else None
        return Published(build_id, tuple(errors), tuple(each_changed))


async def publish(
    job: jobs.WriteJob,
    index_builds: builds.IndexBuildService,
    applier_for: Callable[[pathlib.Path], DocumentApplier],
) -> builds.BuildId | None:
    """`publish_all` of this one job, raising what it raised.

    Returns the new active build, or `None` when the job left the index
    unchanged.
    """
    published = await publish_all([job], index_builds, applier_for)
    (error,) = published.errors

    if error is not None:
        raise error

    return published.build_id


async def _write(applier: DocumentApplier, job: jobs.WriteJob) -> bool:
    match job:
        case jobs.ApplyJob():
            return await applier.apply(job)
        case jobs.RemoveJob():
            return await applier.remove(job)


def publisher(
    config: app_config.AppConfig,
    client: S3Client,
    index_builds: builds.IndexBuildService,
) -> PublishAll:
    """`publish_all`, wired to the configured bucket and these builds."""

    async def publish_batch(batch: Sequence[jobs.WriteJob]) -> Published:
        return await publish_all(batch, index_builds, _applier_for(config, client))

    return publish_batch


async def publish_from_config(
    config: app_config.AppConfig,
    client: S3Client,
    job: jobs.WriteJob,
) -> builds.BuildId | None:
    """`publish` for an entry point outside a request; connects to MongoDB."""
    database = await mongo.get_db(await mongo.get_mongo_client(config), config)
    index_builds = builds.get_index_build_service(database, config, client)
    return await publish(job, index_builds, _applier_for(config, client))


def _applier_for(
    config: app_config.AppConfig,
    client: S3Client,
) -> Callable[[pathlib.Path], DocumentApplier]:
    def applier_for(index_dir: pathlib.Path) -> DocumentApplier:
        return from_config(config, client, index_dir)

    return applier_for


def from_config(
    config: app_config.AppConfig,
    client: S3Client,
    index_dir: pathlib.Path,
) -> DocumentApplier:
    return DocumentApplier(
        chunk_sets=chunk_set_store.S3ChunkSetStore(
            client,
            config.search_store_s3_bucket,
        ),
        writer=tantivy_index.TantivyChunkIndex(index_dir),
    )
