"""Routes the CMS uses to index and delete guides in the internal guidance index.

`PUT /v1/internal-guidance/docs/{documentId}` queues the version its body names,
and `DELETE /v1/internal-guidance/docs/{documentId}?versionId=` queues one
version's removal. The index holds one version per doc; the version is in the
body or query, not the path, so the paths stay the same when more are kept.

These do what `PUT` and `DELETE /documents/{documentId}/versions/{versionId}`
do, which stay as they are for the callers that use them
(`v1/ingestion/router.py` says why both exist). Mounted only when
`INGESTION_MODE` is `http`.
"""

from typing import Annotated

import fastapi

from app.entrypoints.http import dependencies
from app.entrypoints.http.v1.ingestion import router as ingestion_v1
from app.entrypoints.http.v1.ingestion import schemas as schemas_v1
from app.entrypoints.http.v1.internal_guidance.ingestion import schemas
from app.internal_guidance.index import index_schema
from app.internal_guidance.intake import guide_cms
from app.internal_guidance.records import ids

router = fastapi.APIRouter(prefix=f"/v1/{index_schema.INDEX}/docs", tags=["ingestion"])

PATH = "/{documentId}"

DocumentId = Annotated[guide_cms.CmsId, fastapi.Path(alias="documentId")]
VersionId = Annotated[guide_cms.CmsId, fastapi.Query(alias="versionId")]


@router.put(
    PATH,
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=ingestion_v1.UNAVAILABLE,
)
async def index_doc(
    document_id: DocumentId,
    body: schemas.DocIndexRequest,
    queue: dependencies.IndexingQueue,
    config: dependencies.Config,
) -> schemas_v1.Accepted:
    """Queue this version to be prepared, then indexed."""
    return await ingestion_v1.queue_index(
        ids.DocumentId(document_id),
        ids.VersionId(body.version_id),
        body,
        queue,
        config,
    )


@router.delete(
    PATH,
    status_code=fastapi.status.HTTP_202_ACCEPTED,
    responses=ingestion_v1.UNAVAILABLE,
)
async def delete_doc(
    document_id: DocumentId,
    version_id: VersionId,
    queue: dependencies.IndexingQueue,
) -> schemas_v1.Accepted:
    """Queue this version's removal, at every status, from the index and staged files."""
    return await ingestion_v1.queue_removal(
        ids.DocumentId(document_id), ids.VersionId(version_id), queue
    )
