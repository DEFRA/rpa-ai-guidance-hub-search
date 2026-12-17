import asyncio
import contextlib
import copy
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from logging import getLogger
from typing import Any

import fastapi
import fastapi.security
import uvicorn

from app import config as app_config
from app.common import log_utils, metrics, mongo, s3, sqs
from app.entrypoints import queue_consumers
from app.entrypoints.http import dependencies, health, middleware
from app.entrypoints.http.auth import service as auth_service
from app.entrypoints.http.v1.ingestion import router as ingestion_router
from app.entrypoints.http.v1.internal_guidance.ingestion import (
    router as internal_guidance_ingestion_router,
)
from app.entrypoints.http.v1.internal_guidance.search import (
    router as internal_guidance_search_router,
)
from app.entrypoints.http.v1.search import router as search_router
from app.internal_guidance.index import active_index, builds

logger = getLogger(__name__)

GRACEFUL_SHUTDOWN_MARGIN_SECONDS = 5


@asynccontextmanager
async def lifespan(_: fastapi.FastAPI) -> AsyncGenerator[None]:
    config = app_config.get_config()

    if config.use_auth:
        logger.info("Using WebIdentity authentication for API routes")

    client = await mongo.get_mongo_client(config)
    logger.info("MongoDB client connected")

    database = await mongo.get_db(client, config)
    s3_client = s3.get_s3_client(config)
    sqs_client = sqs.get_sqs_client(config)
    index_builds = builds.get_index_build_service(database, config, s3_client)

    await active_index.load(config.search_index_directory, index_builds)

    polling = asyncio.create_task(
        active_index.poll(
            config.search_index_directory,
            index_builds,
            config.index_refresh_interval_seconds,
        )
    )

    try:
        async with (
            queue_consumers.indexing_queue(config, sqs_client, s3_client),
            queue_consumers.index_sync_queue(
                config, sqs_client, s3_client, index_builds
            ),
        ):
            yield
    finally:
        polling.cancel()

        with contextlib.suppress(asyncio.CancelledError):
            await polling

        if client:
            await client.close()
            logger.info("MongoDB client closed")

        # After the consumers, whose handled messages' metrics may still be queued.
        await asyncio.to_thread(metrics.drain)


_known_caller = auth_service.allow_all_known()

# Documents the bearer scheme only; `_require_auth_if_enabled` enforces it.
_bearer_scheme = fastapi.security.HTTPBearer(auto_error=False)


async def _require_auth_if_enabled(
    request: fastapi.Request, config: dependencies.Config
) -> None:
    """Guard a route when `USE_AUTH` is on."""
    if config.use_auth:
        await _known_caller(request, config)


def openapi_schema(app: fastapi.FastAPI, *, auth: bool) -> dict[str, Any]:
    """The app's OpenAPI document, describing authentication only if `auth`."""
    documented = fastapi.FastAPI.openapi(app)

    if auth:
        return documented

    schema = copy.deepcopy(documented)
    schema.get("components", {}).pop("securitySchemes", None)

    for operations in schema["paths"].values():
        for operation in operations.values():
            if isinstance(operation, dict):
                operation.pop("security", None)

    return schema


def create_app(
    ingestion_mode: app_config.IngestionMode | None = None,
    config: app_config.AppConfig | None = None,
) -> fastapi.FastAPI:
    """Build the app, mounting the ingestion routes only in `http` mode.

    The queue consumers run from the lifespan, in either mode.

    A factory rather than a module-level app, so importing this module never
    builds `AppConfig`. Without a `config` it reads the environment's; without
    an explicit mode it uses the config's `INGESTION_MODE`.
    """
    if config is None:
        config = app_config.get_config()

    if ingestion_mode is None:
        ingestion_mode = config.ingestion_mode

    metrics.configure(enabled=config.enable_metrics)

    app = fastapi.FastAPI(lifespan=lifespan, title="RPA Guidance Hub Search API")
    app.add_middleware(middleware.TraceIdMiddleware, header=config.tracing_header)
    app.include_router(health.router)

    protected_routes = fastapi.APIRouter(
        dependencies=[
            fastapi.Depends(_bearer_scheme),
            fastapi.Depends(_require_auth_if_enabled),
        ]
    )
    protected_routes.include_router(search_router.router)
    protected_routes.include_router(internal_guidance_search_router.router)

    if ingestion_mode is app_config.IngestionMode.HTTP:
        protected_routes.include_router(ingestion_router.router)
        protected_routes.include_router(internal_guidance_ingestion_router.router)

    app.include_router(protected_routes)

    use_auth = config.use_auth
    app.openapi = lambda: openapi_schema(app, auth=use_auth)  # type: ignore[method-assign]

    return app


def main() -> None:  # pragma: no cover
    log_utils.install_excepthooks()
    # Before config is read, so a config failure is logged in the right format.
    log_utils.configure_logging()
    config = app_config.get_config()

    if config.http_proxy:
        os.environ["HTTP_PROXY"] = str(config.http_proxy)
        os.environ["HTTPS_PROXY"] = str(config.http_proxy)
    else:
        os.environ.pop("HTTP_PROXY", None)
        os.environ.pop("HTTPS_PROXY", None)

    uvicorn.run(
        "app.entrypoints.fastapi:create_app",
        factory=True,
        host=config.host,
        port=config.port,
        log_config=config.log_config,
        reload=config.python_env == "development",
        timeout_graceful_shutdown=config.sqs_shutdown_timeout_seconds
        + GRACEFUL_SHUTDOWN_MARGIN_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
