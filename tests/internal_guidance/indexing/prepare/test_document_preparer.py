"""Preparing a job stores the version's sections and stages its chunks."""

import uuid

import pytest

from app import config as app_config
from app.internal_guidance.index import index_schema
from app.internal_guidance.indexing.prepare import (
    document_preparer,
    packed_chunking,
)
from app.internal_guidance.intake import guide_markdown, guide_source
from app.internal_guidance.records import (
    chunk_sets,
    ids,
    jsonl,
    source_metadata,
)
from tests.fakes import chunk_set_store as fake_chunk_set_store
from tests.fakes import guide_content as fake_guide_content
from tests.fakes import section_store as fake_section_store
from tests.support import guides

OTHER_DOCUMENT_ID = ids.DocumentId(uuid.UUID("0199b8a2-0000-7000-8000-00000000f0aa"))
MARKDOWN = "# Claims Guidance\n\n## 1 Overview\n\nHold a holding number.\n"


@pytest.fixture
def source():
    return fake_guide_content.InMemoryContent(
        {
            guides.job().content_url: MARKDOWN,
            guides.job(document_id=OTHER_DOCUMENT_ID).content_url: "No title here.",
        },
    )


@pytest.fixture
def sections():
    return fake_section_store.InMemorySectionStore()


@pytest.fixture
def staged():
    return fake_chunk_set_store.InMemoryChunkSetStore()


def _preparer(source, sections, staged):
    return document_preparer.DocumentPreparer(
        reader=guide_source.GuideSource(source, guide_markdown.GuideMarkdownParser()),
        sections=sections,
        strategy=packed_chunking.PackedChunking(),
        chunk_sets=staged,
    )


@pytest.fixture
def preparer(source, sections, staged):
    return _preparer(source, sections, staged)


class TestPrepare:
    async def test_stores_the_sections(self, preparer, sections):
        await preparer.prepare(guides.job())

        header, stored = sections.files[guides.DOCUMENT_ID, guides.VERSION_ID]

        assert (header.title, header.url) == (
            "Claims Guidance",
            f"/guides/{guides.DOCUMENT_ID}",
        )
        assert [section.anchor for section in stored] == ["1-overview"]

    async def test_stages_the_chunks_and_says_where(self, preparer, staged):
        job = guides.job()

        apply_job = await preparer.prepare(job)

        chunk_set = staged.sets[apply_job.chunk_set_key]

        assert [chunk.plain_text for chunk in chunk_set.chunks] == [
            "Hold a holding number.",
        ]
        assert apply_job.chunk_set_key == chunk_sets.key(
            "packed-800-v4",
            job.document_id,
            job.version_id,
            job.status,
        )
        assert (
            apply_job.document_id,
            apply_job.version_id,
            apply_job.status,
            apply_job.occurred_at,
            apply_job.strategy,
        ) == (
            job.document_id,
            job.version_id,
            job.status,
            job.occurred_at,
            "packed-800-v4",
        )

    async def test_preparing_again_stages_the_same_chunks(self, preparer, staged):
        first = await preparer.prepare(guides.job())
        chunk_set = staged.sets[first.chunk_set_key]

        again = await preparer.prepare(guides.job())

        assert (again, staged.sets) == (first, {first.chunk_set_key: chunk_set})

    async def test_stores_nothing_for_a_malformed_guide(
        self,
        preparer,
        sections,
        staged,
    ):
        with pytest.raises(guide_markdown.MalformedGuideError):
            await preparer.prepare(guides.job(document_id=OTHER_DOCUMENT_ID))

        assert (sections.files, staged.sets) == ({}, {})


class TestTheStrategy:
    def test_is_the_one_the_index_holds(self):
        assert packed_chunking.PackedChunking().name == index_schema.CHUNK_STRATEGY


class TestFromConfig:
    async def test_prepares_through_the_configured_bucket(self, moto_s3):
        config = app_config.get_config()
        bucket = config.search_store_s3_bucket
        for name in (guides.BUCKET, bucket):
            moto_s3.create_bucket(
                Bucket=name,
                CreateBucketConfiguration={"LocationConstraint": "eu-west-2"},
            )
        moto_s3.put_object(
            Bucket=guides.BUCKET, Key=guides.content_key(), Body=MARKDOWN
        )

        apply_job = await document_preparer.from_config(config, moto_s3).prepare(
            guides.job()
        )

        stored = {
            item["Key"] for item in moto_s3.list_objects_v2(Bucket=bucket)["Contents"]
        }
        assert stored == {
            apply_job.chunk_set_key,
            jsonl.key(guides.DOCUMENT_ID, guides.VERSION_ID),
        }
        assert apply_job.strategy == index_schema.CHUNK_STRATEGY

    async def test_reads_with_the_readers_it_is_given(self, moto_s3):
        config = app_config.get_config()
        bucket = config.search_store_s3_bucket
        moto_s3.create_bucket(
            Bucket=bucket,
            CreateBucketConfiguration={"LocationConstraint": "eu-west-2"},
        )
        content = fake_guide_content.InMemoryContent(
            {guides.job().content_url: MARKDOWN}
        )
        metadata = source_metadata.GuideMetadata(version_number="1.2")
        reader = guide_source.GuideSource(
            content, guide_markdown.GuideMarkdownParser(), metadata
        )

        preparer = document_preparer.from_config(config, moto_s3, reader)
        await preparer.prepare(guides.job())

        stored = moto_s3.get_object(
            Bucket=bucket, Key=jsonl.key(guides.DOCUMENT_ID, guides.VERSION_ID)
        )
        header, _ = jsonl.loads(stored["Body"].read().decode())
        assert header.source == metadata
