"""HTTP routes the CMS uses to index and delete document versions.

`v1/internal_guidance/ingestion/` has the same routes again, under
`/v1/internal-guidance/docs` with the version in the body or query, so that each
index type gets routes of its own. Both exist because the CMS and the dev
orchestrator's publish script call these, and they must not change until those
have moved; then these can be retired. Both routers call `queue_index` and
`queue_removal`, so a fix to how a request is queued is made once, here.
"""

import logging
from typing import Annotated, Any

import fastapi

from app import config as app_config
from app.common import log_events, tracing
from app.entrypoints.http import dependencies
from app.entrypoints.http.v1.ingestion import schemas
from app.internal_guidance.ingestion import event_queue, models
from app.internal_guidance.intake import guide_cms, guide_content
from app.internal_guidance.records import ids

logger = logging.getLogger(__name__)

router = fastapi.APIRouter(tags=["ingestion"])

PATH = "/documents/{documentId}/versions/{versionId}"
# The version prefix is optional: both paths reach the same handler, and only the
# unprefixed one is in the OpenAPI schema.
VERSIONED_PATH = f"/v1{PATH}"

DocumentId = Annotated[guide_cms.CmsId, fastapi.Path(alias="documentId")]
VersionId = Annotated[guide_cms.CmsId, fastapi.Path(alias="versionId")]

UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    fastapi.status.HTTP_503_SERVICE_UNAVAILABLE: {
        "description": "The request could not be queued; send it again",
    },
}


@router.put(
    VERSIONED_PATH,
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=UNAVAILABLE,
    include_in_schema=False,
)
@router.put(
    PATH,
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=UNAVAILABLE,
)
async def index_version(
    document_id: DocumentId,
    version_id: VersionId,
    body: schemas.IndexRequest,
    queue: dependencies.IndexingQueue,
    config: dependencies.Config,
) -> schemas.Accepted:
    """Queue this version to be prepared, then indexed."""
    return await queue_index(
        ids.DocumentId(document_id), ids.VersionId(version_id), body, queue, config
    )


@router.delete(
    VERSIONED_PATH,
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=UNAVAILABLE,
    include_in_schema=False,
)
@router.delete(
    PATH,
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=UNAVAILABLE,
)
async def delete_version(
    document_id: DocumentId,
    version_id: VersionId,
    queue: dependencies.IndexingQueue,
) -> schemas.Accepted:
    """Queue this version's removal, at every status, from the index and staged files."""
    return await queue_removal(
        ids.DocumentId(document_id), ids.VersionId(version_id), queue
    )


async def queue_index(
    document_id: ids.DocumentId,
    version_id: ids.VersionId,
    body: schemas.IndexRequest,
    queue: event_queue.IndexingQueue,
    config: app_config.AppConfig,
) -> schemas.Accepted:
    """Sends the version's guide event to the indexing queue; every PUT route's work."""
    bucket, _ = guide_content.parse_s3_url(body.content_url)

    if bucket != config.managed_docs_s3_bucket:
        raise fastapi.HTTPException(
            fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"contentUrl must be in the {config.managed_docs_s3_bucket} bucket",
        )

    event = body.to_event(document_id, version_id, _trace_id())
    await _send(queue, event)

    return schemas.Accepted(
        document_id=event.document_id,
        version_id=event.version_id,
        status=body.status,
        operation=schemas.Operation.INDEX,
    )


async def queue_removal(
    document_id: ids.DocumentId,
    version_id: ids.VersionId,
    queue: event_queue.IndexingQueue,
) -> schemas.Accepted:
    """Sends the version's deletion to the indexing queue; every DELETE route's work."""
    event = schemas.delete_event(document_id, version_id, _trace_id())
    await _send(queue, event)

    return schemas.Accepted(
        document_id=event.document_id,
        version_id=event.version_id,
        status=None,
        operation=schemas.Operation.DELETE,
    )


async def _send(queue: event_queue.IndexingQueue, event: models.GuideEvent) -> None:
    try:
        await queue.send(event)
    except Exception as error:
        logger.exception(
            "Failed to queue guide event",
            extra=log_events.failure(
                "guide_event_queue_failed",
                event_type=event.type,
                event_id=event.id,
                document_id=event.document_id,
                version_id=event.version_id,
            ),
        )
        raise fastapi.HTTPException(
            fastapi.status.HTTP_503_SERVICE_UNAVAILABLE,
            "the request could not be queued; send it again",
        ) from error


def _trace_id() -> str | None:
    return tracing.ctx_trace_id.get(None)
