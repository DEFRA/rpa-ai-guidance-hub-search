"""Each request is timed by its route, without the route knowing."""

import fastapi
import pytest
from starlette import testclient

from app.common import metrics
from app.entrypoints.http import metrics_middleware


@pytest.fixture
def millis(mocker):
    return mocker.patch.object(metrics, "millis")


@pytest.fixture
def client():
    app = fastapi.FastAPI()
    app.add_middleware(metrics_middleware.RequestDurationMiddleware, skip={"/health"})

    @app.get("/documents/{document_id}")
    async def document(document_id: str) -> dict[str, str]:
        return {"id": document_id}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return testclient.TestClient(app)


class TestRequestDuration:
    def test_is_sent_by_route_template_and_method(self, client, millis):
        client.get("/documents/abc")

        millis.assert_called_once()
        name, elapsed, dimensions = millis.call_args.args
        assert name == metrics_middleware.DURATION_METRIC
        assert elapsed >= 0
        assert dimensions == {"Route": "/documents/{document_id}", "Method": "GET"}

    def test_is_sent_for_an_error_response(self, client, millis):
        response = client.post("/documents/abc")

        assert response.status_code == 405
        millis.assert_called_once()
        assert millis.call_args.args[2]["Method"] == "POST"

    def test_is_not_sent_for_a_skipped_route(self, client, millis):
        client.get("/health")

        millis.assert_not_called()

    def test_is_not_sent_when_no_route_matches(self, client, millis):
        client.get("/nothing/here")

        millis.assert_not_called()
