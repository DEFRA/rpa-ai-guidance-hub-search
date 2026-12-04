"""The internal guidance index's read routes, named after OpenSearch's where they can be.

`GET /v1/internal-guidance/search`: word search across docs or inside one, by
section or collapsed by doc, and title search.
`GET /v1/internal-guidance/docs/{documentId}/matches`: every place the words are
in one doc.

These answer as `GET /v1/search` and `GET /v1/documents/{documentId}/matches` do,
with the same response bodies, dependencies and metrics, and only rename the
parameters: `documentId` for `tag`, `collapse=documentId` for `group=document`,
and `size` and `from` for `limit` and `offset`. The `/v1` routes stay as they are
for the callers that use them.

Only published documents are found for now.
"""

import enum
import uuid
from typing import Annotated

import fastapi

from app.entrypoints.http.search_v1 import router as search_v1
from app.entrypoints.http.search_v1 import schemas
from app.internal_guidance.index import chunk_index, index_schema
from app.internal_guidance.records import ids, models
from app.internal_guidance.search import document_matches, service

router = fastapi.APIRouter(prefix=f"/v1/{index_schema.INDEX}", tags=["search"])

_MAX_QUERY_LENGTH = 500
_MAX_SECTIONS_PER_DOCUMENT = 20
_STATUSES = frozenset({models.DocumentStatus.PUBLISHED})

Kind = search_v1.Kind
SearchService = Annotated[
    service.SearchService, fastapi.Depends(search_v1.get_search_service)
]
SearchMetrics = Annotated[
    search_v1.SearchMetrics, fastapi.Depends(search_v1.get_search_metrics)
]
MatchFinder = Annotated[
    document_matches.DocumentMatchFinder, fastapi.Depends(search_v1.get_match_finder)
]


class Collapse(enum.StrEnum):
    """The field to collapse results on, as in OpenSearch's field collapsing."""

    DOCUMENT_ID = "documentId"


@router.get(
    "/search",
    summary="Search documents by words, or by title",
)
async def search(
    search_service: SearchService,
    search_metrics: SearchMetrics,
    q: Annotated[
        str | None,
        fastapi.Query(
            max_length=_MAX_QUERY_LENGTH,
            description="Words to find, like Word's Find: any case, anywhere in a "
            "word, several words as one phrase",
        ),
    ] = None,
    title: Annotated[
        str | None,
        fastapi.Query(max_length=_MAX_QUERY_LENGTH, description="A title to look up"),
    ] = None,
    document_id: Annotated[
        uuid.UUID | None,
        fastapi.Query(alias="documentId", description="A document to search inside"),
    ] = None,
    collapse: Annotated[
        Collapse | None,
        fastapi.Query(
            description="`documentId` answers word search with a page of documents "
            "whose sections hold the words, each with its best sections, and the "
            "documents whose title the words cover; `size` and `from` then count "
            "documents",
        ),
    ] = None,
    sections: Annotated[
        int,
        fastapi.Query(
            ge=1,
            le=_MAX_SECTIONS_PER_DOCUMENT,
            description="With `collapse=documentId`: how many of each document's "
            "sections to give, best first",
        ),
    ] = 3,
    size: Annotated[
        int,
        fastapi.Query(ge=1, le=chunk_index.MAX_LIMIT, description="Results per page"),
    ] = 10,
    from_: Annotated[
        int,
        fastapi.Query(alias="from", ge=0, description="Results before the page"),
    ] = 0,
) -> (
    schemas.WordSearchResponse
    | schemas.DocumentSearchResponse
    | schemas.TitleSearchResponse
):
    """Give exactly one of `q` (word search) or `title` (title search)."""
    if (q is None) == (title is None):
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Give exactly one of q or title",
        )

    if collapse is not None and title is not None:
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="collapse is for word search (q) only",
        )

    if title is not None:
        with search_metrics.timed(Kind.TITLES):
            titles = await search_service.search_titles(
                service.TitleSearch(text=title, statuses=_STATUSES, limit=size),
            )

        return schemas.TitleSearchResponse.from_model(titles)

    if collapse is Collapse.DOCUMENT_ID:
        with search_metrics.timed(Kind.DOCUMENTS):
            return await _search_documents(
                search_service,
                service.DocumentSearch(
                    text=q or "",
                    statuses=_STATUSES,
                    tag=document_id,
                    limit=size,
                    offset=from_,
                    sections=sections,
                ),
            )

    with search_metrics.timed(Kind.WORDS):
        try:
            words = await search_service.search_words(
                service.WordSearch(
                    text=q or "",
                    statuses=_STATUSES,
                    tag=document_id,
                    limit=size,
                    offset=from_,
                ),
            )
        except service.TooManyMatchesError as e:
            return schemas.WordSearchResponse.too_many(e)

    return schemas.WordSearchResponse.from_model(words)


@router.get(
    "/docs/{documentId}/matches",
    summary="Where words are in one document",
)
async def matches(
    finder: MatchFinder,
    search_metrics: SearchMetrics,
    document_id: Annotated[uuid.UUID, fastapi.Path(alias="documentId")],
    q: Annotated[
        str,
        fastapi.Query(
            max_length=_MAX_QUERY_LENGTH,
            description="Words to find, like Word's Find: any case, anywhere in a "
            "word, several words as one phrase; exact matches only",
        ),
    ],
) -> schemas.DocumentMatchesResponse:
    """Every match in the document's indexed version, for a page to mark.

    404 when no published version of the document is indexed.
    """
    # A 404's time is not sent: FastAPI drops background tasks when a route raises.
    with search_metrics.timed(Kind.MATCHES):
        found = await finder.matches_in(ids.DocumentId(document_id), q, _STATUSES)

    if found is None:
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_404_NOT_FOUND,
            detail="No document indexed with this ID",
        )

    return schemas.DocumentMatchesResponse.from_model(found)


async def _search_documents(
    search_service: service.SearchService,
    request: service.DocumentSearch,
) -> schemas.DocumentSearchResponse:
    try:
        documents = await search_service.search_documents(request)
    except service.TooManyMatchesError as e:
        return schemas.DocumentSearchResponse.too_many(e)

    return schemas.DocumentSearchResponse.from_model(documents)
