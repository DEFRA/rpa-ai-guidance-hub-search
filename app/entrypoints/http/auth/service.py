import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import fastapi
import jwt

from app import config as app_config
from app.entrypoints.http import dependencies
from app.entrypoints.http.auth import callers

logger = logging.getLogger(__name__)

AUDIENCE = "rpa_ai_guidance_hub_search"

# Logged only: responses stay generic.
_INVALID_TOKEN_REASONS: dict[type[jwt.InvalidTokenError], str] = {
    jwt.InvalidSignatureError: "Token signature is invalid",
    jwt.InvalidIssuerError: "Token issuer is not trusted",
    jwt.InvalidAudienceError: "Token audience is not this API",
    jwt.MissingRequiredClaimError: "Token is missing a required claim",
    jwt.ImmatureSignatureError: "Token is not yet valid",
}

_jwk_client: jwt.PyJWKClient | None = None

CallerCheck = Callable[
    [fastapi.Request, app_config.AppConfig], Awaitable[callers.ServiceCaller]
]


def allow(*names: str) -> CallerCheck:
    """Build a dependency that admits only the named `KnownCallers`."""
    if not names:
        msg = "At least one caller must be specified."
        raise ValueError(msg)

    allowed: set[callers.ServiceCaller] = set()

    for name in names:
        caller = callers.get_caller_by_name(name)

        if caller is None:
            msg = f"Unknown caller: {name}"
            raise ValueError(msg)

        allowed.add(caller)

    async def _check_caller(
        request: fastapi.Request, config: dependencies.Config
    ) -> callers.ServiceCaller:
        claims = await _verify_caller(request, config)

        sub = claims.get("sub")
        caller = (
            callers.get_caller_by_arn(sub, config.aws_account)
            if sub and config.aws_account
            else None
        )

        if caller is None:
            logger.warning("Subject %r is not a known caller", sub)

            raise fastapi.HTTPException(
                status_code=fastapi.status.HTTP_403_FORBIDDEN,
                detail="Forbidden",
            )

        if caller not in allowed:
            logger.warning(
                "Caller %s is not permitted on %s %s",
                caller.name,
                request.method,
                request.url.path,
            )

            raise fastapi.HTTPException(
                status_code=fastapi.status.HTTP_403_FORBIDDEN,
                detail="Forbidden",
            )

        return caller

    return _check_caller


def allow_all_known() -> CallerCheck:
    """Build a dependency that admits every caller in `KnownCallers`."""
    return allow(*callers.KnownCallers)


def _get_jwk_client(jwks_uri: str | None) -> jwt.PyJWKClient:
    """Return the JWKS client, creating it if necessary."""
    global _jwk_client

    if not jwks_uri:
        msg = "WebIdentity auth is enabled but no JWKS URI is configured."
        raise RuntimeError(msg)

    if _jwk_client is None:
        _jwk_client = jwt.PyJWKClient(jwks_uri)

    return _jwk_client


async def _verify_caller(
    request: fastapi.Request, config: app_config.AppConfig
) -> dict[str, Any]:
    """Verify the request's bearer token and return its claims."""
    jwt_client = _get_jwk_client(config.cdp_jwt_jwks_uri)

    scheme, _, token = request.headers.get("Authorization", "").partition(" ")

    if scheme.lower() != "bearer" or not token:
        logger.warning("Missing or malformed Authorization header")

        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed bearer token",
        )

    try:
        signing_key: jwt.PyJWK = await asyncio.to_thread(
            jwt_client.get_signing_key_from_jwt, token
        )
    except (
        jwt.PyJWKClientConnectionError,
        jwt.PyJWKSetError,
        json.JSONDecodeError,
    ) as err:
        logger.error("Could not fetch signing keys")

        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to verify token at this time",
        ) from err
    except jwt.PyJWTError as err:
        logger.warning("No usable signing key for token")

        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        ) from err

    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=config.cdp_jwt_issuer,
            audience=AUDIENCE,
            options={"require": ["exp"]},
        )
    except jwt.ExpiredSignatureError as err:
        logger.warning("Token expired")

        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
        ) from err
    except jwt.InvalidTokenError as err:
        reason = _INVALID_TOKEN_REASONS.get(type(err), "Token is invalid")

        logger.warning("%s (%s)", reason, type(err).__name__)

        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_403_FORBIDDEN,
            detail="Invalid token",
        ) from err

    return claims
