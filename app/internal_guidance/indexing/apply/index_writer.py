"""The index's single writer: publishes each batch of jobs together."""

from collections.abc import Sequence

from app.internal_guidance.index import index_schema
from app.internal_guidance.indexing import jobs
from app.internal_guidance.indexing.apply import document_applier
from app.internal_guidance.records import chunk_set_store, section_store


class IndexWriter:
    def __init__(
        self,
        publish_all: document_applier.PublishAll,
        sections: section_store.SectionStore,
        chunk_sets: chunk_set_store.ChunkSetStore,
        strategy: str = index_schema.CHUNK_STRATEGY,
    ) -> None:
        self._publish_all = publish_all
        self._sections = sections
        self._chunk_sets = chunk_sets
        self._strategy = strategy

    async def write(self, batch: Sequence[jobs.WriteJob]) -> list[Exception | None]:
        """What each job raised, in order, or None; raises if the publish failed."""
        published = await self._publish_all(batch)
        outcomes: list[Exception | None] = []

        changed = published.changed or (True,) * len(batch)

        for job, raised, did_change in zip(
            batch, published.errors, changed, strict=True
        ):
            outcomes.append(raised or await self._after(job, changed=did_change))

        return outcomes

    async def _after(self, job: jobs.WriteJob, *, changed: bool) -> Exception | None:
        """Deletes a removed version's staged files, and those of a skipped apply.

        An apply is skipped when its version was removed or superseded. Its
        chunks may have been staged after the removal cleaned up, so they are
        deleted here too; they can always be prepared again.
        """
        try:
            match job:
                case jobs.RemoveJob():
                    await self._sections.delete(job.document_id, job.version_id)
                    await self._chunk_sets.delete(
                        self._strategy, job.document_id, job.version_id
                    )
                case jobs.ApplyJob() if not changed:
                    await self._chunk_sets.delete(
                        job.strategy, job.document_id, job.version_id
                    )
        except Exception as error:  # fails only this job
            return error

        return None
