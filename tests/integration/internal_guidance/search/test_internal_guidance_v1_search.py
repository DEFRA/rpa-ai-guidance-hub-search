"""`GET /v1/internal-guidance/search` and `.../docs/{documentId}/matches`.

They answer as the `/v1` routes do, with OpenSearch's parameter names.
"""

import logging
import uuid

import fastapi.testclient
import pytest

import app.entrypoints.fastapi
from app.common import log_utils
from app.entrypoints.http.v1.search import router as search_v1
from app.internal_guidance.index import active_index
from app.internal_guidance.records import ids, models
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
        Section("2 Mapping", 1, ("Map the land before you claim.",)),
        Section("3 Records", 1, ("Keep land records for six years.",)),
    ],
)
WOODLAND_ID = ids.DocumentId(uuid.UUID("0199b8a2-0000-7000-8000-0000000000bb"))
WOODLAND = fixtures.document(
    [
        Section("1 Planting", 1, ("Plant trees on the land.",)),
        Section("2 Payments", 1, ("Land grants are paid yearly.",)),
    ],
    fixtures.header(
        document_id=WOODLAND_ID,
        version_id=ids.VersionId(uuid.UUID("0199b8a2-0000-7000-8000-0000000000bc")),
        title="Woodland Claims Guidance",
    ),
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
# Five published sections hold "land": three in CLAIMS, then two in WOODLAND.
LAND_SECTIONS = ["Overview", "Mapping", "Records", "Planting", "Payments"]


@pytest.fixture
async def index():
    built = fake_chunk_index.InMemoryChunkIndex()
    await built.replace_document(*CLAIMS)
    await built.replace_document(*WOODLAND)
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


def _search(client, **params):
    response = client.get(SEARCH, params=params)

    assert response.status_code == 200

    return response.json()


def _headings(body):
    return [hit["heading"] for hit in body["results"]]


class TestSearch:
    @pytest.mark.parametrize(
        ("params", "v1_params"),
        [
            pytest.param({"q": "land"}, {"q": "land"}, id="words"),
            pytest.param(
                {"q": "land", "documentId": str(WOODLAND_ID)},
                {"q": "land", "tag": str(WOODLAND_ID)},
                id="inside-a-document",
            ),
            pytest.param(
                {"q": "land", "size": 2, "from": 2},
                {"q": "land", "limit": 2, "offset": 2},
                id="paged",
            ),
            pytest.param(
                {"q": "land", "collapse": "documentId", "sections": 2, "size": 1},
                {"q": "land", "group": "document", "sections": 2, "limit": 1},
                id="collapsed",
            ),
            pytest.param(
                {"title": "claims guidance", "size": 1},
                {"title": "claims guidance", "limit": 1},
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

    def test_finds_every_published_document_without_a_document_id(self, client):
        body = _search(client, q="land")

        assert _headings(body) == LAND_SECTIONS
        assert body["total"] == 5

    def test_document_id_searches_inside_that_document_only(self, client):
        body = _search(client, q="land", documentId=str(WOODLAND_ID))

        assert _headings(body) == ["Planting", "Payments"]
        assert {hit["documentId"] for hit in body["results"]} == {str(WOODLAND_ID)}
        assert body["total"] == 2

    def test_size_limits_the_page(self, client):
        body = _search(client, q="land", size=2)

        assert _headings(body) == LAND_SECTIONS[:2]
        assert body["total"] == 5

    def test_from_skips_results(self, client):
        body = _search(client, q="land", size=2, **{"from": 2})

        assert _headings(body) == LAND_SECTIONS[2:4]
        assert body["total"] == 5

    @pytest.mark.parametrize("count", [1, 2])
    def test_sections_limits_each_collapsed_document(self, client, count):
        body = _search(client, q="land", collapse="documentId", sections=count)

        assert [
            (document["documentId"], len(document["sections"]))
            for document in body["results"]
        ] == [(str(fixtures.DOCUMENT_ID), count), (str(WOODLAND_ID), count)]

    def test_size_counts_collapsed_documents(self, client):
        body = _search(client, q="land", collapse="documentId", size=1)

        (document,) = body["results"]
        assert document["documentId"] == str(fixtures.DOCUMENT_ID)
        assert [hit["heading"] for hit in document["sections"]] == LAND_SECTIONS[:3]
        assert body["total"] == 2

    @pytest.mark.parametrize(
        ("size", "titles"),
        [
            pytest.param(1, ["Claims Guidance"], id="one"),
            pytest.param(2, ["Claims Guidance", "Woodland Claims Guidance"], id="two"),
        ],
    )
    def test_size_limits_titles(self, client, size, titles):
        body = _search(client, title="claims guidance", size=size)

        assert [hit["documentTitle"] for hit in body["results"]] == titles

    def test_finds_only_published_documents(self, client):
        body = _search(client, q="land")

        assert {hit["documentTitle"] for hit in body["results"]} == {
            "Claims Guidance",
            "Woodland Claims Guidance",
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
