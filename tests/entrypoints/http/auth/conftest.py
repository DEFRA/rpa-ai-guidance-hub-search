import contextlib
from collections.abc import Callable, Iterator
from typing import Any

import fastapi
import jwt
import pytest
import vcr
from fastapi import testclient

from app import config
from app.entrypoints.http.auth import callers, service
from tests.entrypoints.http.auth import jwks


@pytest.fixture
def auth_config() -> config.AppConfig:
    return config.get_config().model_copy(
        update={
            "aws_account": jwks.ACCOUNT,
            "cdp_jwt_issuer": jwks.ISSUER,
            "cdp_jwt_jwks_uri": jwks.JWKS_URI,
            "use_auth": True,
        }
    )


@pytest.fixture
def auth_env(monkeypatch) -> jwt.PyJWKClient:
    """A cold JWKS client per test, and a second known caller."""
    client = jwt.PyJWKClient(jwks.JWKS_URI)
    monkeypatch.setattr(service, "_jwk_client", client)

    monkeypatch.setitem(
        callers.CALLERS_BY_NAME,
        jwks.OTHER_CALLER,
        callers.ServiceCaller(name=jwks.OTHER_CALLER),
    )

    return client


@pytest.fixture
def jwks_cassette(request) -> Callable[[str], contextlib.AbstractContextManager]:
    """Play back `cassettes/<name>.yaml` as the JWKS endpoint; any other request fails."""
    request.getfixturevalue("auth_env")

    @contextlib.contextmanager
    def _use(name: str) -> Iterator[Any]:
        recorder = vcr.VCR(record_mode="none")
        path = jwks.CASSETTES / f"{name}.yaml"

        with recorder.use_cassette(str(path)) as cassette:
            yield cassette

    return _use


@pytest.fixture
def make_client(auth_config) -> Callable[..., testclient.TestClient]:
    def _make(
        app: fastapi.FastAPI, cfg: config.AppConfig | None = None
    ) -> testclient.TestClient:
        chosen = cfg or auth_config
        app.dependency_overrides[config.get_config] = lambda: chosen

        return testclient.TestClient(app, raise_server_exceptions=False)

    return _make
