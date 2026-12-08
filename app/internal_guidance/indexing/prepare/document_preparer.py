"""The one preparer: turns a guide version into sections and staged chunks.

Its reader turns the version into a `SourceDocument`, which becomes
canonical sections. The sections are stored, then chunked by the keyword
index's strategy and staged as a chunk set. The returned `ApplyJob` names that
chunk set; preparing never touches the index. Wiring lives in `from_config`.
"""

import asyncio
import hashlib
import logging
from typing import TYPE_CHECKING

from app import config as app_config
from app.common import log_events
from app.internal_guidance.indexing import jobs
from app.internal_guidance.indexing.prepare import (
    chunking,
    packed_chunking,
    sectioning,
    sources,
)
from app.internal_guidance.intake import guide_content, guide_markdown, guide_source
from app.internal_guidance.records import (
    chunk_set_store,
    chunk_sets,
    section_store,
)

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client

logger = logging.getLogger(__name__)


class DocumentPreparer:
    """Implements `stages.Preparer`."""

    def __init__(
        self,
        reader: sources.SourceReader,
        sections: section_store.SectionStore,
        strategy: chunking.ChunkingStrategy,
        chunk_sets: chunk_set_store.ChunkSetStore,
    ) -> None:
        self._reader = reader
        self._sections = sections
        self._strategy = strategy
        self._chunk_sets = chunk_sets

    async def prepare(self, job: jobs.IndexJob) -> jobs.ApplyJob:
        """Idempotent: the same job stores the same sections under the same keys.

        The sections are stored before the chunks are staged, so nothing is
        ever applied that the canonical records can't rebuild.
        """
        document = await self._reader.read(job)
        sections = sectioning.build(document)
        chunks = await asyncio.to_thread(self._strategy.chunk, sections)
        staged = chunk_sets.ChunkSet(
            document.header, self._strategy.name, tuple(chunks)
        )

        await self._sections.put(document.header, sections)
        key = await self._chunk_sets.put(staged)

        header = document.header
        logger.info(
            "Prepared version",
            extra=log_events.event(
                "version_prepared",
                source_type=job.source_type,
                document_id=header.document_id,
                version_id=header.version_id,
                status=header.status,
                sections=len(sections),
                chunks=len(chunks),
                strategy=self._strategy.name,
            ),
        )

        return jobs.ApplyJob(
            document_id=header.document_id,
            version_id=header.version_id,
            status=header.status,
            occurred_at=header.occurred_at,
            strategy=self._strategy.name,
            chunk_set_key=key,
            content_hash=hashlib.sha256(chunk_sets.dumps(staged).encode()).hexdigest(),
        )


def from_config(
    config: app_config.AppConfig,
    client: S3Client,
    reader: sources.SourceReader | None = None,
) -> DocumentPreparer:
    """Without a `reader`, the guide is read from S3 with no metadata."""
    if reader is None:
        reader = guide_source.GuideSource(
            guide_content.S3ContentSource(client),
            guide_markdown.GuideMarkdownParser(),
        )

    return DocumentPreparer(
        reader=reader,
        sections=section_store.S3SectionStore(client, config.search_store_s3_bucket),
        strategy=packed_chunking.PackedChunking(),
        chunk_sets=chunk_set_store.S3ChunkSetStore(
            client,
            config.search_store_s3_bucket,
        ),
    )
