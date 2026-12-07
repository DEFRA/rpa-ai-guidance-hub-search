"""`PUT` and `DELETE /v1/internal-guidance/docs/{documentId}` queue guide events
as the `/documents/{documentId}/versions/{versionId}` routes do."""

import datetime as dt
import uuid

import fastapi.testclient
import pytest

from app import config as app_config
from app.entrypoints import fastapi as entrypoint
from app.entrypoints.http import dependencies
from app.internal_guidance.ingestion import models as ingestion_models
from tests.support import guides

PATH = f"/v1/internal-guidance/docs/{guides.DOCUMENT_ID}"
DELETE = {"versionId": str(guides.VERSION_ID)}
MANAGED_DOCS = app_config.get_config().managed_docs_s3_bucket
CONTENT_URL = guides.job(bucket=MANAGED_DOCS).content_url
TITLE = "Claims Guidance"


def _body(**fields):
    return {
        "versionId": str(guides.VERSION_ID),
        "sourceType": "guide",
        "status": "published",
        "occurredAt": "2026-11-12T10:00:00Z",
        "contentUrl": CONTENT_URL,
        "metadata": {"guideTitle": TITLE},
        **fields,
    }


class RecordingQueue:
    """Implements `event_queue.IndexingQueue`, keeping what it was sent."""

    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[ingestion_models.GuideEvent] = []
        self._error = error

    async def send(self, event: ingestion_models.GuideEvent) -> None:
        if self._error is not None:
            raise self._error

        self.sent.append(event)


@pytest.fixture
def queue():
    return RecordingQueue()


def _client(queue, mode=app_config.IngestionMode.HTTP):
    app = entrypoint.create_app(mode)
    app.dependency_overrides[dependencies.get_indexing_queue] = lambda: queue
    return fastapi.testclient.TestClient(app)


@pytest.fixture
def client(queue):
    return _client(queue)


def _without_id_and_time(event):
    return event.model_dump(exclude={"id", "time"})


class TestIndex:
    def test_queues_the_event_the_v1_route_queues(self, client, queue):
        body = _body(versionNumber="1.2", title=TITLE)
        v1_body = {name: value for name, value in body.items() if name != "versionId"}
        v1_path = f"/documents/{guides.DOCUMENT_ID}/versions/{guides.VERSION_ID}"
        trace = {"x-cdp-request-id": "trace-1"}

        response = client.put(PATH, json=body, headers=trace)
        v1 = client.put(v1_path, json=v1_body, headers=trace)

        assert response.status_code == v1.status_code == 202
        assert (
            response.json()
            == v1.json()
            == {
                "documentId": str(guides.DOCUMENT_ID),
                "versionId": str(guides.VERSION_ID),
                "status": "published",
                "operation": "index",
            }
        )
        event, v1_event = queue.sent
        assert isinstance(event, ingestion_models.GuideVersionPublishedV1)
        assert _without_id_and_time(event) == _without_id_and_time(v1_event)
        assert event.cdprequestid == "trace-1"

    def test_refuses_content_outside_the_managed_docs_bucket(self, client, queue):
        url = guides.job(bucket="someone-elses-bucket").content_url

        response = client.put(PATH, json=_body(contentUrl=url))

        assert response.status_code == 422
        assert MANAGED_DOCS in response.text
        assert queue.sent == []

    @pytest.mark.parametrize(
        "fields",
        [
            pytest.param({"versionId": None}, id="no-version-id"),
            pytest.param({"versionId": str(uuid.uuid4())}, id="version-not-cms"),
            pytest.param({"content": {"markdown": "# Title\n"}}, id="inline-content"),
            pytest.param({"status": "ready_for_publish"}, id="not-published"),
            pytest.param({"metadata": {"owner": "Team"}}, id="no-title"),
        ],
    )
    def test_rejects_an_invalid_body(self, client, queue, fields):
        response = client.put(PATH, json=_body(**fields))

        assert response.status_code == 422
        assert queue.sent == []

    def test_rejects_a_document_id_that_is_not_the_cms(self, client, queue):
        path = f"/v1/internal-guidance/docs/{uuid.uuid4()}"

        assert client.put(path, json=_body()).status_code == 422
        assert queue.sent == []

    def test_replies_503_when_the_event_cannot_be_queued(self):
        client = _client(RecordingQueue(RuntimeError("SQS is down")))

        assert client.put(PATH, json=_body()).status_code == 503


class TestDelete:
    def test_queues_a_deleted_event_and_replies_202(self, client, queue):
        before = dt.datetime.now(dt.UTC)

        response = client.delete(
            PATH, params=DELETE, headers={"x-cdp-request-id": "trace-2"}
        )

        assert response.status_code == 202
        assert response.json() == {
            "documentId": str(guides.DOCUMENT_ID),
            "versionId": str(guides.VERSION_ID),
            "status": None,
            "operation": "delete",
        }
        (event,) = queue.sent
        assert isinstance(event, ingestion_models.GuideVersionDeletedV1)
        assert (event.document_id, event.version_id) == (
            guides.DOCUMENT_ID,
            guides.VERSION_ID,
        )
        assert event.time >= before
        assert event.cdprequestid == "trace-2"

    @pytest.mark.parametrize(
        "params",
        [
            pytest.param({}, id="no-version-id"),
            pytest.param({"versionId": "not-a-uuid"}, id="bad-version-id"),
        ],
    )
    def test_rejects_a_missing_or_bad_version(self, client, queue, params):
        assert client.delete(PATH, params=params).status_code == 422
        assert queue.sent == []

    def test_replies_503_when_the_event_cannot_be_queued(self):
        client = _client(RecordingQueue(RuntimeError("SQS is down")))

        assert client.delete(PATH, params=DELETE).status_code == 503


class TestS3Mode:
    def test_leaves_out_both_routes(self, queue):
        client = _client(queue, app_config.IngestionMode.S3)

        assert client.put(PATH, json=_body()).status_code == 404
        assert client.delete(PATH, params=DELETE).status_code == 404
        assert queue.sent == []
