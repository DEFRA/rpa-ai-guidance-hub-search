"""Reads one guide version from S3 into a `SourceDocument`."""

import asyncio

from app.internal_guidance.indexing import jobs
from app.internal_guidance.indexing.prepare import sources
from app.internal_guidance.intake import guide_content, guide_markdown
from app.internal_guidance.records import source_metadata


class GuideSource:
    """Implements `sources.SourceReader` for `SourceType.GUIDE`."""

    def __init__(
        self,
        content_source: guide_content.ContentSource,
        parser: guide_markdown.GuideMarkdownParser,
        metadata: source_metadata.GuideMetadata | None = None,
        title: str | None = None,
    ) -> None:
        self._content_source = content_source
        self._parser = parser
        self._metadata = metadata
        self._title = title

    async def read(self, job: jobs.IndexJob) -> sources.SourceDocument:
        markdown = await self._content_source.read(job.content_url)

        return await asyncio.to_thread(
            self._parser.parse, job, markdown, self._metadata, self._title
        )
