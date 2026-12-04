"""`GET /v1/internal-guidance/search` and `.../docs/{documentId}/matches`.

They answer as the `/v1` routes do, with OpenSearch's parameter names.
"""

import logging
import uuid

import fastapi.testclient
import pytest

import app.entrypoints.fastapi
from app import config as app_config
from app.common import log_utils, metrics
from app.entrypoints.http.search_v1 import router as search_v1
from app.internal_guidance.index import active_index
from app.internal_guidance.records import models
from app.internal_guidance.search import document_matches, service
from tests.fakes import chunk_index as fake_chunk_index
from tests.fakes import section_store as fake_section_store
from tests.support import chunks as fixtures

SEARCH = "/v1/internal-guidance/search"

Section = fixtures.Section
CLAIMS = fixtures.document(
    [
        Section("1 Overview", 1, ("Check the land use first.",)),
        Section("1.1 Scope", 2, ("Who it is for.",)),
    ],
)
DRAFT_ID = uuid.UUID("0199b8a2-0000-7000-8000-0000000000aa")
DRAFT = fixtures.document(
    [Section("1 Land", 1, ("Draft land rules.",))],
    fixtures.header(
        document_id=DRAFT_ID,
        status=models.DocumentStatus.READY_FOR_PUBLISH,
        title="Woodland Guidance",
    ),
)


@pytest.fixture
async def index():
    built = fake_chunk_index.InMemoryChunkIndex()
    await built.replace_document(*CLAIMS)
    await built.replace_document(*DRAFT)
    return built


@pytest.fixture
async def sections():
    store = fake_section_store.InMemorySectionStore()
    await store.put(
        *fixtures.sections([Section("1 Overview", 1, ("Check the land use first.",))])
    )
    await store.put(
        *fixtures.sections([Section("1 Land", 1, ("Draft land rules.",))], DRAFT[0])
    )
    return store


@pytest.fixture
def client(index, sections):
    application = app.entrypoints.fastapi.create_app()
    application.dependency_overrides[active_index.get_chunk_index] = lambda: index
    application.dependency_overrides[search_v1.get_match_finder] = lambda: (
        document_matches.DocumentMatchFinder(index, sections)
    )
    return fastapi.testclient.TestClient(application)


def _without_query_id(body):
    return {name: value for name, value in body.items() if name != "queryId"}


class TestSearch:
    @pytest.mark.parametrize(
        ("params", "v1_params"),
        [
            pytest.param({"q": "land use"}, {"q": "land use"}, id="words"),
            pytest.param(
                {"q": "who", "documentId": str(fixtures.DOCUMENT_ID)},
                {"q": "who", "tag": str(fixtures.DOCUMENT_ID)},
                id="inside-a-document",
            ),
            pytest.param(
                {"q": "the", "size": 1, "from": 0},
                {"q": "the", "limit": 1, "offset": 0},
                id="paged",
            ),
            pytest.param(
                {"q": "land", "collapse": "documentId", "sections": 1},
                {"q": "land", "group": "document", "sections": 1},
                id="collapsed",
            ),
            pytest.param(
                {"title": "clams guidance", "size": 2},
                {"title": "clams guidance", "limit": 2},
                id="titles",
            ),
        ],
    )
    def test_answers_as_the_v1_search_does(self, client, params, v1_params):
        response = client.get(SEARCH, params=params)
        v1 = client.get("/v1/search", params=v1_params)

        assert response.status_code == v1.status_code == 200
        assert response.json()["results"]
        assert _without_query_id(response.json()) == _without_query_id(v1.json())

    def test_from_skips_results_as_offset_does(self, client):
        response = client.get(SEARCH, params={"q": "the", "from": 1})
        v1 = client.get("/v1/search", params={"q": "the", "offset": 1})

        assert response.json()["results"] == v1.json()["results"] == []
        assert response.json()["total"] == v1.json()["total"] == 1

    def test_finds_only_published_documents(self, client):
        response = client.get(SEARCH, params={"q": "land"})

        assert {hit["documentTitle"] for hit in response.json()["results"]} == {
            "Claims Guidance",
        }

    def test_says_when_there_are_too_many_matches(self, client, mocker):
        mocker.patch.object(service, "MAX_MATCHES", 0)

        response = client.get(SEARCH, params={"q": "land"})

        assert response.status_code == 200
        assert response.json()["tooManyMatches"] is True

    @pytest.mark.parametrize(
        "params",
        [
            pytest.param({}, id="neither q nor title"),
            pytest.param({"q": "land", "title": "claims"}, id="both q and title"),
            pytest.param(
                {"title": "claims", "collapse": "documentId"}, id="collapsed titles"
            ),
            pytest.param({"q": "land", "collapse": "document"}, id="bad collapse"),
            pytest.param({"q": "land", "documentId": "nope"}, id="bad document id"),
            pytest.param({"q": "land", "size": 0}, id="size 0"),
            pytest.param({"q": "land", "from": -1}, id="negative from"),
            pytest.param({"q": "x" * 501}, id="q too long"),
        ],
    )
    def test_refuses_a_bad_request(self, client, params):
        assert client.get(SEARCH, params=params).status_code == 422

    def test_never_logs_the_search_text(self, client, caplog):
        caplog.set_level(logging.INFO)
        caplog.handler.addFilter(log_utils.ExtraFieldsFilter())

        response = client.get(SEARCH, params={"q": "Jo Bloggs land"})

        assert response.status_code == 200
        service_records = [r for r in caplog.records if not r.name.startswith("httpx")]
        assert not any(
            "Bloggs" in record.getMessage() or "Bloggs" in str(vars(record))
            for record in service_records
        )


class TestDocMatches:
    def test_answers_as_the_v1_matches_do(self, client):
        document_id = CLAIMS[0].document_id

        response = client.get(
            f"/v1/internal-guidance/docs/{document_id}/matches",
            params={"q": "land use"},
        )
        v1 = client.get(
            f"/v1/documents/{document_id}/matches", params={"q": "land use"}
        )

        assert response.status_code == v1.status_code == 200
        assert response.json() == v1.json()
        assert response.json()["sections"][0]["matches"] == [
            {"start": 21, "end": 29, "text": "land use"},
        ]

    @pytest.mark.parametrize(
        "document_id",
        [
            pytest.param(DRAFT_ID, id="not published"),
            pytest.param(
                uuid.UUID("0199b8a2-0000-7000-8000-0000000000ff"), id="unknown"
            ),
        ],
    )
    def test_is_not_found_without_a_published_version(self, client, document_id):
        response = client.get(
            f"/v1/internal-guidance/docs/{document_id}/matches",
            params={"q": "land"},
        )

        assert response.status_code == 404

    @pytest.mark.parametrize(
        ("document_id", "params"),
        [
            pytest.param(CLAIMS[0].document_id, {}, id="no q"),
            pytest.param("not-a-uuid", {"q": "land"}, id="bad id"),
        ],
    )
    def test_refuses_a_bad_request(self, client, document_id, params):
        response = client.get(
            f"/v1/internal-guidance/docs/{document_id}/matches", params=params
        )

        assert response.status_code == 422


class TestMetrics:
    @pytest.fixture
    def millis(self, mocker):
        return mocker.patch.object(metrics, "millis")

    @pytest.fixture
    def metrics_on(self, client):
        on = app_config.get_config().model_copy(update={"enable_metrics": True})
        client.app.dependency_overrides[app_config.get_config] = lambda: on
        return client

    @pytest.mark.parametrize(
        ("path", "params", "kind"),
        [
            pytest.param(SEARCH, {"q": "land"}, "words", id="words"),
            pytest.param(
                SEARCH, {"q": "land", "collapse": "documentId"}, "documents", id="docs"
            ),
            pytest.param(SEARCH, {"title": "claims"}, "titles", id="titles"),
            pytest.param(
                f"/v1/internal-guidance/docs/{CLAIMS[0].document_id}/matches",
                {"q": "land"},
                "matches",
                id="matches",
            ),
        ],
    )
    def test_times_each_search_as_the_v1_routes_do(
        self, metrics_on, millis, path, params, kind
    ):
        response = metrics_on.get(path, params=params)

        assert response.status_code == 200
        by_kind, across_kinds = millis.await_args_list
        assert by_kind.args[0] == search_v1.DURATION_METRIC
        assert by_kind.args[2] == {
            "Index": "internal-guidance",
            "Retrieval": "keyword",
            "Kind": kind,
        }
        assert across_kinds.args[2] == {
            "Index": "internal-guidance",
            "Retrieval": "keyword",
        }
