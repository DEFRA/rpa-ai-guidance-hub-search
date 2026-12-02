"""Applying a job writes its staged chunks, and nothing else, to the index."""

import dataclasses
import uuid

import pytest
import tantivy

from app import config as app_config
from app.internal_guidance.index import (
    builds,
    chunk_index,
    index_schema,
    tantivy_index,
    tantivy_schema,
)
from app.internal_guidance.indexing import jobs
from app.internal_guidance.indexing.apply import document_applier
from app.internal_guidance.records import chunk_set_store, chunk_sets, ids, models
from tests.fakes import builds as fake_builds
from tests.fakes import chunk_index as fake_chunk_index
from tests.fakes import chunk_set_store as fake_chunk_set_store
from tests.support import chunks as fixtures

NEXT_VERSION_ID = ids.VersionId(uuid.UUID("0199b8a2-0000-7000-8000-00000000f003"))
EVERYONE = frozenset(models.DocumentStatus)
STRATEGY = fixtures.FIXTURE_STRATEGY


def _staged(text, version_id=fixtures.VERSION_ID):
    header, chunks = fixtures.document(
        [fixtures.Section("1 Overview", 1, (text,))],
        fixtures.header(version_id=version_id),
    )

    return chunk_sets.ChunkSet(header, STRATEGY, tuple(chunks))


def _job(chunk_set):
    header = chunk_set.header
    return jobs.ApplyJob(
        document_id=header.document_id,
        version_id=header.version_id,
        status=header.status,
        occurred_at=header.occurred_at,
        strategy=chunk_set.strategy,
        chunk_set_key=chunk_set.key,
    )


@pytest.fixture
def staged():
    return fake_chunk_set_store.InMemoryChunkSetStore()


@pytest.fixture
def index():
    return fake_chunk_index.InMemoryChunkIndex()


@pytest.fixture
def applier(staged, index):
    return document_applier.DocumentApplier(staged, index, STRATEGY)


async def _found(index, text):
    query = chunk_index.ChunkQuery(text=text, statuses=EVERYONE)
    return [hit.version_id for hit in (await index.search(query)).hits]


class TestApply:
    async def test_writes_the_staged_chunks(self, applier, staged, index):
        key = await staged.put(_staged("Hold a holding number."))

        await applier.apply(_job(staged.sets[key]))

        assert await _found(index, "holding number") == [fixtures.VERSION_ID]

    async def test_a_newer_version_replaces_the_old_one(self, applier, staged, index):
        old = _staged("Hold a holding number.")
        new = _staged("Rewritten for orchards.", NEXT_VERSION_ID)
        await staged.put(old)
        await staged.put(new)
        await applier.apply(_job(old))

        await applier.apply(_job(new))

        assert await _found(index, "holding") == []
        assert await _found(index, "orchards") == [NEXT_VERSION_ID]

    async def test_applying_again_changes_nothing(self, applier, staged, index):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        await applier.apply(_job(chunk_set))

        await applier.apply(_job(chunk_set))

        assert await _found(index, "holding") == [fixtures.VERSION_ID]

    async def test_refuses_another_strategys_chunks(self, staged, index):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        applier = document_applier.DocumentApplier(staged, index, "packed-400")

        job = _job(chunk_set)

        with pytest.raises(document_applier.ChunkSetMismatchError, match="packed-400"):
            await applier.apply(job)

        assert await _found(index, "holding") == []

    async def test_refuses_a_chunk_set_that_is_not_the_jobs(
        self,
        applier,
        staged,
        index,
    ):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        job = dataclasses.replace(_job(chunk_set), version_id=NEXT_VERSION_ID)

        with pytest.raises(document_applier.ChunkSetMismatchError):
            await applier.apply(job)

        assert await _found(index, "holding") == []

    async def test_raises_when_nothing_is_staged(self, applier):
        job = _job(_staged("Never staged."))

        with pytest.raises(document_applier.ChunkSetNotFoundError):
            await applier.apply(job)

    async def test_says_it_changed_the_index(self, applier, staged):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)

        assert await applier.apply(_job(chunk_set)) is True

    async def test_skips_a_version_older_than_the_one_indexed(
        self, applier, staged, index
    ):
        old = _staged("Hold a holding number.")
        new = _staged("Rewritten for orchards.", NEXT_VERSION_ID)
        await staged.put(old)
        await staged.put(new)
        await applier.apply(_job(new))

        assert await applier.apply(_job(old)) is False

        assert await _found(index, "holding") == []
        assert await _found(index, "orchards") == [NEXT_VERSION_ID]

    async def test_orders_only_time_ordered_ids(self, applier, staged, index):
        """A UUIDv4 sorts below a v7 by chance, not because it is older."""
        random_id = ids.VersionId(uuid.UUID("00000000-0000-4000-8000-000000000001"))
        indexed = _staged("Hold a holding number.")
        other = _staged("Rewritten for orchards.", random_id)
        await staged.put(indexed)
        await staged.put(other)
        await applier.apply(_job(indexed))

        assert await applier.apply(_job(other)) is True

        assert await _found(index, "orchards") == [random_id]


class FailingWrites(fake_chunk_index.InMemoryChunkIndex):
    async def replace_document(self, *_):
        msg = "disk full"
        raise OSError(msg)

    async def remove_version(self, *_):
        msg = "disk full"
        raise OSError(msg)


class TestFailedWrites:
    async def test_a_failed_apply_is_an_index_write_error(self, staged):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        applier = document_applier.DocumentApplier(staged, FailingWrites(), STRATEGY)
        job = _job(chunk_set)

        with pytest.raises(document_applier.IndexWriteError) as raised:
            await applier.apply(job)

        assert isinstance(raised.value.__cause__, OSError)

    async def test_a_failed_removal_is_an_index_write_error(self, staged):
        applier = document_applier.DocumentApplier(staged, FailingWrites(), STRATEGY)
        job = _remove()

        with pytest.raises(document_applier.IndexWriteError):
            await applier.remove(job)


class TestStaleApplies:
    """A delayed or retried apply can't undo a newer version or a deletion."""

    async def test_refuses_an_older_version_after_the_newer_is_removed(
        self, applier, staged, index
    ):
        old = _staged("Hold a holding number.")
        new = _staged("Rewritten for orchards.", NEXT_VERSION_ID)
        await staged.put(old)
        await staged.put(new)
        await applier.apply(_job(new))
        await applier.remove(_remove(NEXT_VERSION_ID))

        assert await applier.apply(_job(old)) is False

        assert await _found(index, "holding") == []
        assert await _found(index, "orchards") == []

    async def test_refuses_the_removed_version_itself(self, applier, staged, index):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        await applier.apply(_job(chunk_set))
        await applier.remove(_remove())

        assert await applier.apply(_job(chunk_set)) is False

        assert await _found(index, "holding") == []

    async def test_refuses_a_version_removed_before_it_was_applied(
        self, applier, staged, index
    ):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)

        assert await applier.remove(_remove()) is True
        assert await applier.apply(_job(chunk_set)) is False

        assert await _found(index, "holding") == []

    async def test_skips_a_removed_version_without_reading_its_chunks(
        self, applier, index
    ):
        await applier.remove(_remove())

        assert await applier.apply(_job(_staged("Never staged."))) is False

        assert await _found(index, "staged") == []

    async def test_removing_a_pending_version_keeps_the_indexed_one(
        self, applier, staged, index
    ):
        live = _staged("Hold a holding number.")
        pending = _staged("Rewritten for orchards.", NEXT_VERSION_ID)
        await staged.put(live)
        await staged.put(pending)
        await applier.apply(_job(live))

        assert await applier.remove(_remove(NEXT_VERSION_ID)) is True

        assert await applier.apply(_job(pending)) is False
        assert await _found(index, "holding") == [fixtures.VERSION_ID]
        assert await _found(index, "orchards") == []

    async def test_refuses_an_older_version_after_an_empty_newer_one(
        self, applier, staged, index
    ):
        old = _staged("Hold a holding number.")
        empty = chunk_sets.ChunkSet(
            fixtures.header(version_id=NEXT_VERSION_ID), STRATEGY, ()
        )
        await staged.put(old)
        await staged.put(empty)
        await applier.apply(_job(old))
        await applier.apply(_job(empty))

        assert await applier.apply(_job(old)) is False

        assert await _found(index, "holding") == []

    async def test_a_newer_version_is_applied_after_a_removal(
        self, applier, staged, index
    ):
        old = _staged("Hold a holding number.")
        new = _staged("Rewritten for orchards.", NEXT_VERSION_ID)
        await staged.put(old)
        await staged.put(new)
        await applier.apply(_job(old))
        await applier.remove(_remove())

        assert await applier.apply(_job(new)) is True

        assert await _found(index, "orchards") == [NEXT_VERSION_ID]

    async def test_removing_twice_changes_nothing_the_second_time(
        self, applier, staged
    ):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        await applier.apply(_job(chunk_set))
        await applier.remove(_remove())

        assert await applier.remove(_remove()) is False


def _remove(version_id=fixtures.VERSION_ID):
    return jobs.RemoveJob(
        document_id=fixtures.DOCUMENT_ID,
        version_id=version_id,
        occurred_at=fixtures.OCCURRED_AT,
    )


class TestRemove:
    async def test_removes_the_indexed_version(self, applier, staged, index):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        await applier.apply(_job(chunk_set))

        assert await applier.remove(_remove()) is True

        assert await _found(index, "holding") == []

    async def test_leaves_another_indexed_version(self, applier, staged, index):
        chunk_set = _staged("Hold a holding number.")
        await staged.put(chunk_set)
        await applier.apply(_job(chunk_set))

        await applier.remove(_remove(NEXT_VERSION_ID))

        assert await _found(index, "holding") == [fixtures.VERSION_ID]

    async def test_records_a_version_of_an_absent_document(self, applier):
        assert await applier.remove(_remove()) is True

    async def test_changes_nothing_for_an_older_version(self, applier):
        await applier.remove(_remove(NEXT_VERSION_ID))

        assert await applier.remove(_remove()) is False

    def test_needs_a_timezone(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            jobs.RemoveJob(
                document_id=fixtures.DOCUMENT_ID,
                version_id=fixtures.VERSION_ID,
                occurred_at=fixtures.OCCURRED_AT.replace(tzinfo=None),
            )


SECOND_DOCUMENT_ID = ids.DocumentId(uuid.UUID("0199b8a2-0000-7000-8000-00000000f0bb"))


@pytest.fixture
def index_builds():
    return builds.IndexBuildService(
        fake_builds.InMemoryBuildStore(),
        fake_builds.InMemoryActiveBuild(),
    )


@pytest.fixture
def applier_for(staged):
    def build(directory):
        return document_applier.DocumentApplier(
            staged,
            tantivy_index.TantivyChunkIndex(directory),
            STRATEGY,
        )

    return build


def _documents_in(directory):
    index = tantivy.Index.open(str(directory))
    tantivy_schema.register_tokenizers(index)
    searcher = index.searcher()
    hits = searcher.search(tantivy.Query.all_query(), 100).hits
    docs = [searcher.doc(address) for _, address in hits]
    return sorted(
        {doc["document_id"][0] for doc in docs if doc["kind"] != ["marker"]},
    )


async def _stage(staged, text, document_id=fixtures.DOCUMENT_ID):
    header, chunks = fixtures.document(
        [fixtures.Section("1 Overview", 1, (text,))],
        fixtures.header(document_id=document_id),
    )
    chunk_set = chunk_sets.ChunkSet(header, STRATEGY, tuple(chunks))
    await staged.put(chunk_set)
    return _job(chunk_set)


class TestPublish:
    async def test_publishes_the_first_build(
        self,
        index_builds,
        applier_for,
        staged,
        tmp_path,
    ):
        job = await _stage(staged, "Hold a holding number.")

        build_id = await document_applier.publish(job, index_builds, applier_for)

        assert await index_builds.active_build() == build_id
        assert await index_builds.load(tmp_path / "check") == build_id
        assert _documents_in(tmp_path / "check") == [str(fixtures.DOCUMENT_ID)]

    async def test_builds_on_the_active_build(
        self,
        index_builds,
        applier_for,
        staged,
        tmp_path,
    ):
        first_job = await _stage(staged, "Hold a holding number.")
        second_job = await _stage(staged, "Licences.", SECOND_DOCUMENT_ID)
        first = await document_applier.publish(first_job, index_builds, applier_for)

        second = await document_applier.publish(second_job, index_builds, applier_for)

        assert second != first
        await index_builds.load(tmp_path / "check")
        assert _documents_in(tmp_path / "check") == sorted(
            [str(fixtures.DOCUMENT_ID), str(SECOND_DOCUMENT_ID)],
        )

    async def test_publishes_nothing_when_applying_fails(
        self,
        index_builds,
        applier_for,
    ):
        job = _job(_staged("Never staged."))

        with pytest.raises(document_applier.ChunkSetNotFoundError):
            await document_applier.publish(
                job,
                index_builds,
                applier_for,
            )

        assert await index_builds.active_build() is None

    async def test_publishes_a_removal(
        self,
        index_builds,
        applier_for,
        staged,
        tmp_path,
    ):
        first_job = await _stage(staged, "Hold a holding number.")
        second_job = await _stage(staged, "Licences.", SECOND_DOCUMENT_ID)
        await document_applier.publish(first_job, index_builds, applier_for)
        await document_applier.publish(second_job, index_builds, applier_for)

        build_id = await document_applier.publish(_remove(), index_builds, applier_for)

        assert await index_builds.active_build() == build_id
        await index_builds.load(tmp_path / "check")
        assert _documents_in(tmp_path / "check") == [str(SECOND_DOCUMENT_ID)]

    async def test_publishes_nothing_when_nothing_changed(
        self,
        index_builds,
        applier_for,
        staged,
    ):
        job = await _stage(staged, "Hold a holding number.")
        active = await document_applier.publish(job, index_builds, applier_for)

        removed = await document_applier.publish(_remove(), index_builds, applier_for)

        again = await document_applier.publish(_remove(), index_builds, applier_for)

        assert again is None
        assert await index_builds.active_build() == removed
        assert removed != active

    async def test_publishes_a_batch_as_one_build(
        self,
        index_builds,
        applier_for,
        staged,
        tmp_path,
        mocker,
    ):
        first_job = await _stage(staged, "Hold a holding number.")
        second_job = await _stage(staged, "Licences.", SECOND_DOCUMENT_ID)
        uploads = mocker.spy(index_builds, "publish")

        published = await document_applier.publish_all(
            [first_job, second_job], index_builds, applier_for
        )

        assert published.errors == (None, None)
        assert await index_builds.active_build() == published.build_id
        assert uploads.await_count == 1
        await index_builds.load(tmp_path / "check")
        assert _documents_in(tmp_path / "check") == sorted(
            [str(fixtures.DOCUMENT_ID), str(SECOND_DOCUMENT_ID)],
        )

    async def test_publishes_the_rest_of_a_batch_when_one_job_fails(
        self,
        index_builds,
        applier_for,
        staged,
        tmp_path,
    ):
        never_staged = _job(_staged("Never staged."))
        job = await _stage(staged, "Licences.", SECOND_DOCUMENT_ID)

        published = await document_applier.publish_all(
            [never_staged, job], index_builds, applier_for
        )

        failed, applied = published.errors
        assert isinstance(failed, document_applier.ChunkSetNotFoundError)
        assert applied is None
        await index_builds.load(tmp_path / "check")
        assert _documents_in(tmp_path / "check") == [str(SECOND_DOCUMENT_ID)]

    async def test_publishes_nothing_when_a_write_fails_after_committing(
        self,
        index_builds,
        staged,
    ):
        first_job = await _stage(staged, "Hold a holding number.")
        failing_job = await _stage(staged, "Licences.", SECOND_DOCUMENT_ID)

        class FailsAfterCommitting(tantivy_index.TantivyChunkIndex):
            async def replace_document(self, header, chunks):
                await super().replace_document(header, chunks)
                if header.document_id == SECOND_DOCUMENT_ID:
                    msg = "reload failed"
                    raise RuntimeError(msg)

        def applier_for(directory):
            return document_applier.DocumentApplier(
                staged, FailsAfterCommitting(directory), STRATEGY
            )

        with pytest.raises(document_applier.IndexWriteError):
            await document_applier.publish_all(
                [first_job, failing_job], index_builds, applier_for
            )

        assert await index_builds.active_build() is None

    async def test_publishes_no_build_for_a_batch_that_changed_nothing(
        self,
        index_builds,
        applier_for,
        staged,
    ):
        job = await _stage(staged, "Hold a holding number.")
        await document_applier.publish(job, index_builds, applier_for)
        removed = await document_applier.publish(_remove(), index_builds, applier_for)

        published = await document_applier.publish_all(
            [_remove(), _remove()], index_builds, applier_for
        )

        assert published == document_applier.Published(
            None, (None, None), (False, False)
        )
        assert await index_builds.active_build() == removed

    async def test_publishes_from_config(self, mocker, tmp_path):
        config = app_config.get_config()
        database = mocker.sentinel.database
        mongo_client = mocker.patch(
            "app.common.mongo.get_mongo_client", mocker.AsyncMock()
        )
        mocker.patch("app.common.mongo.get_db", mocker.AsyncMock(return_value=database))
        index_builds = mocker.patch(
            "app.internal_guidance.index.builds.get_index_build_service"
        )
        publish = mocker.patch(
            "app.internal_guidance.indexing.apply.document_applier.publish",
            mocker.AsyncMock(return_value="build"),
        )
        job = _job(_staged("Anything."))

        built = await document_applier.publish_from_config(
            config, mocker.sentinel.s3, job
        )

        assert built == "build"
        mongo_client.assert_awaited_once_with(config)
        index_builds.assert_called_once_with(database, config, mocker.sentinel.s3)
        published, builds_used, applier_for = publish.await_args.args
        assert (published, builds_used) == (job, index_builds.return_value)
        applier = applier_for(tmp_path)
        assert applier._chunk_sets._client is mocker.sentinel.s3
        assert applier._chunk_sets._bucket == config.search_store_s3_bucket


class TestFromConfig:
    async def test_applies_a_chunk_set_staged_in_the_configured_bucket(
        self,
        moto_s3,
        tmp_path,
    ):
        config = app_config.get_config()
        bucket = config.search_store_s3_bucket
        moto_s3.create_bucket(
            Bucket=bucket,
            CreateBucketConfiguration={"LocationConstraint": "eu-west-2"},
        )
        fixture_set = _staged("Hold a holding number.")
        chunk_set = dataclasses.replace(
            fixture_set,
            strategy=index_schema.CHUNK_STRATEGY,
            chunks=tuple(
                dataclasses.replace(chunk, strategy=index_schema.CHUNK_STRATEGY)
                for chunk in fixture_set.chunks
            ),
        )
        await chunk_set_store.S3ChunkSetStore(moto_s3, bucket).put(chunk_set)

        await document_applier.from_config(config, moto_s3, tmp_path).apply(
            _job(chunk_set)
        )

        index = tantivy.Index.open(str(tmp_path))
        tantivy_schema.register_tokenizers(index)
        assert index.searcher().num_docs == len(chunk_set.chunks) + 2
