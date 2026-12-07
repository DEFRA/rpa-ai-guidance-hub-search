"""The internal guidance index's read routes, named after OpenSearch's where they can be.

`GET /v1/internal-guidance/search`: word search across docs or inside one, by
section or collapsed by doc, and title search.
`GET /v1/internal-guidance/docs/{documentId}/matches`: every place the words are
in one doc.

These answer as `GET /v1/search` and `GET /v1/documents/{documentId}/matches` do,
with the same response bodies, dependencies and handling (`answer_search` and
`find_matches`), and only rename the parameters: `documentId` for `tag`,
`collapse=documentId` for `group=document`, and `size` and `from` for `limit` and
`offset`. The `/v1` routes stay as they are for the callers that use them;
`v1/search/router.py` says why both exist.

Only published documents are found for now.
"""

import enum
import uuid
from typing import Annotated

import fastapi

from app.entrypoints.http.v1.search import router as search_v1
from app.entrypoints.http.v1.search import schemas
from app.internal_guidance.index import chunk_index, index_schema
from app.internal_guidance.search import document_matches, service

router = fastapi.APIRouter(prefix=f"/v1/{index_schema.INDEX}", tags=["search"])

SearchService = Annotated[
    service.SearchService, fastapi.Depends(search_v1.get_search_service)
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
    q: Annotated[
        str | None,
        fastapi.Query(
            max_length=search_v1.MAX_QUERY_LENGTH,
            description="Words to find, like Word's Find: any case, anywhere in a "
            "word, several words as one phrase",
        ),
    ] = None,
    title: Annotated[
        str | None,
        fastapi.Query(
            max_length=search_v1.MAX_QUERY_LENGTH, description="A title to look up"
        ),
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
            le=search_v1.MAX_SECTIONS_PER_DOCUMENT,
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
    return await search_v1.answer_search(
        search_service,
        q=q,
        title=title,
        document_id=document_id,
        grouped=collapse is Collapse.DOCUMENT_ID,
        grouping_name="collapse",
        sections=sections,
        size=size,
        offset=from_,
    )


@router.get(
    "/docs/{documentId}/matches",
    summary="Where words are in one document",
)
async def matches(
    finder: MatchFinder,
    document_id: Annotated[uuid.UUID, fastapi.Path(alias="documentId")],
    q: Annotated[
        str,
        fastapi.Query(
            max_length=search_v1.MAX_QUERY_LENGTH,
            description="Words to find, like Word's Find: any case, anywhere in a "
            "word, several words as one phrase; exact matches only",
        ),
    ],
) -> schemas.DocumentMatchesResponse:
    """Every match in the document's indexed version, for a page to mark.

    404 when no published version of the document is indexed.
    """
    return await search_v1.find_matches(finder, document_id, q)
