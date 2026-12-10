"""`GET /v1/search`: word search across documents or inside one, by section or
grouped by document, and title search. `GET /v1/documents/{documentId}/matches`:
every place the words are in one document.

Only published documents are found for now.

`v1/internal_guidance/search/` has the same routes again, under
`/v1/internal-guidance` with OpenSearch's parameter names, so that each index
type gets routes of its own. Both exist because the UI calls these, and they
must not change until it has moved; then these can be retired. Both routers
declare only their own parameters and call `answer_search` and `find_matches`,
so a fix to how a search is answered is made once, here.
"""

import enum
import uuid
from typing import Annotated

import fastapi

from app.entrypoints.http import dependencies, search_metrics
from app.entrypoints.http.v1.search import schemas
from app.internal_guidance.index import chunk_index
from app.internal_guidance.records import ids, models, section_store
from app.internal_guidance.search import document_matches, keyword_search, service

router = fastapi.APIRouter(prefix="/v1", tags=["search"])

MAX_QUERY_LENGTH = 500
MAX_SECTIONS_PER_DOCUMENT = 20
_STATUSES = frozenset({models.DocumentStatus.PUBLISHED})


class Grouping(enum.StrEnum):
    DOCUMENT = "document"


def get_search_service(
    index: dependencies.ChunkIndex,
) -> service.SearchService:
    return search_metrics.MeasuredSearch(keyword_search.KeywordSearch(index))


@router.get(
    "/search",
    summary="Search documents by words, or by title",
)
async def search(
    search_service: Annotated[
        service.SearchService, fastapi.Depends(get_search_service)
    ],
    q: Annotated[
        str | None,
        fastapi.Query(
            max_length=MAX_QUERY_LENGTH,
            description="Words to find, like Word's Find: any case, anywhere in a "
            "word, several words as one phrase",
        ),
    ] = None,
    title: Annotated[
        str | None,
        fastapi.Query(max_length=MAX_QUERY_LENGTH, description="A title to look up"),
    ] = None,
    tag: Annotated[
        uuid.UUID | None,
        fastapi.Query(description="A document or version ID to search inside"),
    ] = None,
    group: Annotated[
        Grouping | None,
        fastapi.Query(
            description="`document` answers word search with a page of documents "
            "whose sections hold the words, each with its best sections, and the "
            "documents whose title the words cover; `limit` and `offset` then "
            "count documents",
        ),
    ] = None,
    sections: Annotated[
        int,
        fastapi.Query(
            ge=1,
            le=MAX_SECTIONS_PER_DOCUMENT,
            description="With `group=document`: how many of each document's "
            "sections to give, best first",
        ),
    ] = 3,
    limit: Annotated[int, fastapi.Query(ge=1, le=chunk_index.MAX_LIMIT)] = 10,
    offset: Annotated[int, fastapi.Query(ge=0)] = 0,
) -> (
    schemas.WordSearchResponse
    | schemas.DocumentSearchResponse
    | schemas.TitleSearchResponse
):
    """Give exactly one of `q` (word search) or `title` (title search)."""
    return await answer_search(
        search_service,
        q=q,
        title=title,
        document_id=tag,
        grouped=group is Grouping.DOCUMENT,
        grouping_name="group",
        sections=sections,
        size=limit,
        offset=offset,
    )


def get_match_finder(
    index: dependencies.ChunkIndex,
    config: dependencies.Config,
    client: dependencies.S3,
) -> document_matches.MatchFinder:
    return search_metrics.MeasuredMatchFinder(
        document_matches.DocumentMatchFinder(
            index,
            section_store.S3SectionStore(client, config.search_store_s3_bucket),
        )
    )


@router.get(
    "/documents/{documentId}/matches",
    summary="Where words are in one document",
)
async def matches(
    finder: Annotated[document_matches.MatchFinder, fastapi.Depends(get_match_finder)],
    document_id: Annotated[uuid.UUID, fastapi.Path(alias="documentId")],
    q: Annotated[
        str,
        fastapi.Query(
            max_length=MAX_QUERY_LENGTH,
            description="Words to find, like Word's Find: any case, anywhere in a "
            "word, several words as one phrase; exact matches only",
        ),
    ],
) -> schemas.DocumentMatchesResponse:
    """Every match in the document's indexed version, for a page to mark.

    404 when no published version of the document is indexed.
    """
    return await find_matches(finder, document_id, q)


async def answer_search(
    search_service: service.SearchService,
    *,
    q: str | None,
    title: str | None,
    document_id: uuid.UUID | None,
    grouped: bool,
    grouping_name: str,
    sections: int,
    size: int,
    offset: int,
) -> (
    schemas.WordSearchResponse
    | schemas.DocumentSearchResponse
    | schemas.TitleSearchResponse
):
    """Answers a search; every search route's work, whatever it names its parameters.

    `grouping_name` is the route's name for its grouping parameter, for its errors.
    """
    if (q is None) == (title is None):
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Give exactly one of q or title",
        )

    if grouped and title is not None:
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{grouping_name} is for word search (q) only",
        )

    if title is not None:
        titles = await search_service.search_titles(
            service.TitleSearch(text=title, statuses=_STATUSES, limit=size),
        )

        return schemas.TitleSearchResponse.from_model(titles)

    if grouped:
        return await _search_documents(
            search_service,
            service.DocumentSearch(
                text=q or "",
                statuses=_STATUSES,
                tag=document_id,
                limit=size,
                offset=offset,
                sections=sections,
            ),
        )

    return await _search_words(
        search_service,
        service.WordSearch(
            text=q or "",
            statuses=_STATUSES,
            tag=document_id,
            limit=size,
            offset=offset,
        ),
    )


async def find_matches(
    finder: document_matches.MatchFinder,
    document_id: uuid.UUID,
    q: str,
) -> schemas.DocumentMatchesResponse:
    """Every match in a published document; every matches route's work."""
    found = await finder.matches_in(ids.DocumentId(document_id), q, _STATUSES)

    if found is None:
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_404_NOT_FOUND,
            detail="No document indexed with this ID",
        )

    return schemas.DocumentMatchesResponse.from_model(found)


async def _search_words(
    search_service: service.SearchService,
    request: service.WordSearch,
) -> schemas.WordSearchResponse:
    try:
        words = await search_service.search_words(request)
    except service.TooManyMatchesError as e:
        return schemas.WordSearchResponse.too_many(e)

    return schemas.WordSearchResponse.from_model(words)


async def _search_documents(
    search_service: service.SearchService,
    request: service.DocumentSearch,
) -> schemas.DocumentSearchResponse:
    try:
        documents = await search_service.search_documents(request)
    except service.TooManyMatchesError as e:
        return schemas.DocumentSearchResponse.too_many(e)

    return schemas.DocumentSearchResponse.from_model(documents)
