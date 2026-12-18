from unittest import mock

import fastapi
import pytest

from app.entrypoints.http.auth import callers, service

ACCOUNT = "123456789012"
API_ARN = f"arn:aws:iam::{ACCOUNT}:role/rpa-ai-guidance-hub-api"
CONFIG = mock.MagicMock(aws_account=ACCOUNT)


@pytest.fixture
def mock_claims(mocker):
    def _set(sub: str) -> None:
        mocker.patch.object(
            service, "_verify_caller", mock.AsyncMock(return_value={"sub": sub})
        )

    return _set


class TestAllow:
    def test_no_callers_raises(self):
        with pytest.raises(ValueError, match="At least one caller"):
            service.allow()

    def test_unknown_caller_raises(self):
        with pytest.raises(ValueError, match="Unknown caller: unknown-service"):
            service.allow("unknown-service")

    async def test_allowed_caller_is_returned(self, mock_claims):
        mock_claims(API_ARN)
        check = service.allow(callers.KnownCallers.GUIDANCE_HUB_API)

        caller = await check(mock.MagicMock(), CONFIG)

        assert caller.name == "rpa-ai-guidance-hub-api"

    async def test_unrecognised_arn_is_forbidden(self, mock_claims):
        mock_claims(f"arn:aws:iam::{ACCOUNT}:role/unknown-service")
        check = service.allow(callers.KnownCallers.GUIDANCE_HUB_API)

        with pytest.raises(fastapi.HTTPException) as exc:
            await check(mock.MagicMock(), CONFIG)

        assert exc.value.status_code == fastapi.status.HTTP_403_FORBIDDEN

    async def test_missing_sub_is_forbidden(self, mocker):
        mocker.patch.object(service, "_verify_caller", mock.AsyncMock(return_value={}))
        check = service.allow(callers.KnownCallers.GUIDANCE_HUB_API)

        with pytest.raises(fastapi.HTTPException) as exc:
            await check(mock.MagicMock(), CONFIG)

        assert exc.value.status_code == fastapi.status.HTTP_403_FORBIDDEN


class TestAllowAllKnown:
    async def test_admits_every_known_caller(self, mock_claims):
        check = service.allow_all_known()

        for known in callers.KnownCallers:
            mock_claims(callers.CALLERS_BY_NAME[known].arn(ACCOUNT))

            caller = await check(mock.MagicMock(), CONFIG)

            assert caller.name == known


class TestGetJwkClient:
    def test_no_jwks_uri_raises(self, monkeypatch):
        monkeypatch.setattr(service, "_jwk_client", None)

        with pytest.raises(RuntimeError, match="no JWKS URI"):
            service._get_jwk_client(None)


@pytest.mark.usefixtures("auth_env")
class TestVerifyCaller:
    @pytest.mark.parametrize(
        "header",
        [None, "", "Bearer", "Bearer ", "Basic abc.def.ghi", "abc.def.ghi"],
    )
    async def test_missing_or_non_bearer_header_is_unauthorised(
        self, auth_config, header
    ):
        request = mock.MagicMock(
            headers={} if header is None else {"Authorization": header}
        )

        with pytest.raises(fastapi.HTTPException) as exc:
            await service._verify_caller(request, auth_config)

        assert exc.value.status_code == fastapi.status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
    async def test_bearer_prefix_is_stripped(
        self, mocker, auth_env, auth_config, scheme
    ):
        get_key = mocker.patch.object(
            auth_env, "get_signing_key_from_jwt", return_value=mock.MagicMock()
        )
        decode = mocker.patch("jwt.decode", return_value={"sub": "x"})
        request = mock.MagicMock(headers={"Authorization": f"{scheme} abc.def.ghi"})

        claims = await service._verify_caller(request, auth_config)

        assert claims == {"sub": "x"}
        get_key.assert_called_once_with("abc.def.ghi")
        assert decode.call_args.args[0] == "abc.def.ghi"
