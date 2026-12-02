"""The index writer publishes each batch together, and reports each job's outcome."""

import uuid

import pytest

from app.internal_guidance.index import builds, tantivy_index
from app.internal_guidance.indexing import jobs
from app.internal_guidance.indexing.apply import document_applier, index_writer
from app.internal_guidance.records import chunk_sets, ids
from tests.fakes import builds as fake_builds
from tests.fakes import chunk_set_store as fake_chunk_set_store
from tests.fakes import section_store as fake_section_store
from tests.support import chunks as fixtures
from tests.support import events, guides

OTHER_VERSION_ID = ids.VersionId(uuid.UUID("0199b8a2-0000-7000-8000-00000000f003"))


class FakePublish:
    """Stands in for `publish_all`: records each batch, answers with `errors`."""

    def __init__(self, errors=None, raises=None, changed=()):
        self.batches = []
        self._changed = tuple(changed)
        self._errors = errors
        self._raises = raises

    async def __call__(self, batch):
        self.batches.append(list(batch))

        if self._raises is not None:
            raise self._raises

        errors = self._errors or [None] * len(batch)
        return document_applier.Published(
            build_id=None, errors=tuple(errors), changed=self._changed
        )


class FailingDelete(fake_chunk_set_store.InMemoryChunkSetStore):
    async def delete(self, *_args):
        msg = "S3 refused the delete"
        raise RuntimeError(msg)


class FailsFirstRead(fake_chunk_set_store.InMemoryChunkSetStore):
    """A chunk set store whose first read fails, as S3 might for a moment."""

    def __init__(self):
        super().__init__()
        self._failed = False

    async def get(self, key):
        if not self._failed:
            self._failed = True
            msg = "S3 timed out"
            raise TimeoutError(msg)

        return await super().get(key)


def _writer(publish, chunk_sets=None, sections=None):
    return index_writer.IndexWriter(
        publish_all=publish,
        sections=sections or fake_section_store.InMemorySectionStore(),
        chunk_sets=chunk_sets or fake_chunk_set_store.InMemoryChunkSetStore(),
        strategy=fixtures.FIXTURE_STRATEGY,
    )


async def _stage(sections, chunk_set_store, version_id=guides.VERSION_ID):
    """Stores a version's sections and stages its chunks; returns its apply job."""
    header, records = fixtures.sections(
        [fixtures.Section("1 Overview", 1, ("Hold a holding number.",))],
        fixtures.header(document_id=guides.DOCUMENT_ID, version_id=version_id),
    )
    chunk_set = chunk_sets.ChunkSet(
        header,
        fixtures.FIXTURE_STRATEGY,
        tuple(fixtures.chunks_of(records)),
    )
    await sections.put(header, records)
    await chunk_set_store.put(chunk_set)

    return jobs.ApplyJob(
        document_id=header.document_id,
        version_id=header.version_id,
        status=header.status,
        occurred_at=header.occurred_at,
        strategy=chunk_set.strategy,
        chunk_set_key=chunk_set.key,
    )


class TestPublishing:
    async def test_publishes_the_whole_batch_together_in_order(self):
        publish = FakePublish()
        batch = [events.apply_job("k/1"), events.remove_job(), events.apply_job("k/2")]

        outcomes = await _writer(publish).write(batch)

        assert publish.batches == [batch]
        assert outcomes == [None, None, None]

    async def test_reports_what_each_job_raised(self):
        missing = document_applier.ChunkSetNotFoundError("nothing staged")
        publish = FakePublish(errors=[None, missing])

        outcomes = await _writer(publish).write(
            [events.apply_job("k/1"), events.apply_job("k/2")]
        )

        assert outcomes == [None, missing]

    async def test_raises_what_failed_the_whole_publish(self):
        writer = _writer(
            FakePublish(raises=document_applier.IndexWriteError("write failed"))
        )
        batch = [events.apply_job()]

        with pytest.raises(document_applier.IndexWriteError):
            await writer.write(batch)


class TestRemoval:
    async def test_deletes_only_the_removed_version_s_staged_files(self):
        sections = fake_section_store.InMemorySectionStore()
        staged = fake_chunk_set_store.InMemoryChunkSetStore()
        removed = await _stage(sections, staged)
        kept = await _stage(sections, staged, OTHER_VERSION_ID)

        await _writer(FakePublish(), staged, sections).write([events.remove_job()])

        assert await sections.get(removed.document_id, removed.version_id) is None
        assert await staged.get(removed.chunk_set_key) is None
        assert await sections.get(kept.document_id, kept.version_id) is not None
        assert await staged.get(kept.chunk_set_key) is not None

    async def test_keeps_the_files_of_a_removal_that_failed(self):
        sections = fake_section_store.InMemorySectionStore()
        staged = fake_chunk_set_store.InMemoryChunkSetStore()
        job = await _stage(sections, staged)
        error = RuntimeError("write failed")

        outcomes = await _writer(FakePublish(errors=[error]), staged, sections).write(
            [events.remove_job()]
        )

        assert outcomes == [error]
        assert await sections.get(job.document_id, job.version_id) is not None
        assert await staged.get(job.chunk_set_key) is not None

    async def test_fails_only_the_removal_whose_cleanup_failed(self):
        outcomes = await _writer(FakePublish(), FailingDelete()).write(
            [events.remove_job(), events.apply_job()]
        )

        assert isinstance(outcomes[0], RuntimeError)
        assert outcomes[1] is None


@pytest.fixture
def index_builds():
    return builds.IndexBuildService(
        fake_builds.InMemoryBuildStore(),
        fake_builds.InMemoryActiveBuild(),
    )


def _publishing_writer(index_builds, sections, staged):
    """A writer over the real `publish_all`, against an in-memory build store."""

    def applier_for(directory):
        return document_applier.DocumentApplier(
            staged,
            tantivy_index.TantivyChunkIndex(directory),
            fixtures.FIXTURE_STRATEGY,
        )

    async def publish(batch):
        return await document_applier.publish_all(batch, index_builds, applier_for)

    return _writer(publish, staged, sections)


async def _indexed_version(index_builds, directory):
    await index_builds.load(directory)
    return await tantivy_index.TantivyChunkIndex(directory).indexed_version(
        guides.DOCUMENT_ID
    )


class TestRetries:
    """A retried apply succeeds once its version's removal deleted its files."""

    async def test_an_apply_whose_read_failed_succeeds_after_the_removal(
        self, index_builds, tmp_path
    ):
        sections = fake_section_store.InMemorySectionStore()
        staged = FailsFirstRead()
        apply = await _stage(sections, staged)
        writer = _publishing_writer(index_builds, sections, staged)
        failed, removed = await writer.write([apply, events.remove_job()])

        retried = await writer.write([apply])

        assert isinstance(failed, TimeoutError)
        assert removed is None
        assert await staged.get(apply.chunk_set_key) is None
        assert retried == [None]
        assert await _indexed_version(index_builds, tmp_path / "check") is None

    async def test_a_batch_delivered_again_succeeds(self, index_builds, tmp_path):
        sections = fake_section_store.InMemorySectionStore()
        staged = fake_chunk_set_store.InMemoryChunkSetStore()
        batch = [await _stage(sections, staged), events.remove_job()]
        writer = _publishing_writer(index_builds, sections, staged)
        first = await writer.write(batch)

        again = await writer.write(batch)

        assert first == [None, None]
        assert again == [None, None]
        assert await _indexed_version(index_builds, tmp_path / "check") is None


class TestSkippedApply:
    async def test_deletes_the_chunks_staged_for_a_skipped_apply(self):
        sections = fake_section_store.InMemorySectionStore()
        staged = fake_chunk_set_store.InMemoryChunkSetStore()
        skipped = await _stage(sections, staged)

        outcomes = await _writer(FakePublish(changed=[False]), staged, sections).write(
            [skipped]
        )

        assert outcomes == [None]
        assert await staged.get(skipped.chunk_set_key) is None

    async def test_keeps_the_chunks_of_an_applied_job(self):
        sections = fake_section_store.InMemorySectionStore()
        staged = fake_chunk_set_store.InMemoryChunkSetStore()
        applied = await _stage(sections, staged)

        await _writer(FakePublish(changed=[True]), staged, sections).write([applied])

        assert await staged.get(applied.chunk_set_key) is not None
