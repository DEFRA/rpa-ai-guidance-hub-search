"""What the CMS sends to `PUT /v1/internal-guidance/docs/{documentId}` (camelCase).

The body of `PUT /documents/{documentId}/versions/{versionId}`, with the version
in it rather than in the path. The reply is the same `Accepted`.
"""

from app.entrypoints.http.v1.ingestion import schemas
from app.internal_guidance.intake import guide_cms


class DocIndexRequest(schemas.IndexRequest):
    """Index this published version, whose content is at `contentUrl`."""

    version_id: guide_cms.CmsId
