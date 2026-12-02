"""`GET /v1/search`: word search across documents or inside one, by section or
grouped by document, and title search. `GET /v1/documents/{documentId}/matches`:
every place the words are in one document.

Only published documents are found for now.

Each search is timed (`SearchDuration`, by index and retrieval, with and without its
kind) when metrics are on. The metric is sent after the response, so a search never
waits for it.
"""

import contextlib
import dataclasses
import enum
import time
import uuid
from collections.abc import Iterator, Mapping
from typing import Annotated

import fastapi

from app import config as app_config
from app.common import metrics, s3
from app.index import active_index, chunk_index, index_schema
from app.records import ids, models, section_store
from app.search import document_matches, keyword_search, service
from app.search.v1 import schemas

router = fastapi.APIRouter(prefix="/v1", tags=["search"])

_MAX_QUERY_LENGTH = 500
_MAX_SECTIONS_PER_DOCUMENT = 20
_STATUSES = frozenset({models.DocumentStatus.PUBLISHED})


DURATION_METRIC = "SearchDuration"


class Grouping(enum.StrEnum):
    DOCUMENT = "document"


class Kind(enum.StrEnum):
    """Which search was made: the `Kind` dimension."""

    WORDS = "words"
    DOCUMENTS = "documents"
    TITLES = "titles"
    MATCHES = "matches"


@dataclasses.dataclass(frozen=True, slots=True)
class SearchMetrics:
    """Times searches, and sends the times after the response when metrics are on."""

    enabled: bool
    background: fastapi.BackgroundTasks
    dimensions: Mapping[str, str]

    @contextlib.contextmanager
    def timed(self, kind: Kind) -> Iterator[None]:
        """Times the block; a block that raises is not sent."""
        started = time.perf_counter()

        yield

        if self.enabled:
            elapsed = (time.perf_counter() - started) * 1000
            self.background.add_task(_send, elapsed, self.dimensions, kind)


async def _send(elapsed: float, dimensions: Mapping[str, str], kind: Kind) -> None:
    """Sends the time by kind, and across kinds.

    Percentiles of separate series can't be combined afterwards, so a search time
    across every kind needs a series of its own.
    """
    await metrics.millis(DURATION_METRIC, elapsed, {**dimensions, "Kind": kind})
    await metrics.millis(DURATION_METRIC, elapsed, dimensions)


def get_search_metrics(
    config: app_config.Config,
    background: fastapi.BackgroundTasks,
) -> SearchMetrics:
    """Times searches of the index `get_search_service` searches, and how."""
    return SearchMetrics(
        config.enable_metrics,
        background,
        {"Index": index_schema.INDEX, "Retrieval": index_schema.RETRIEVAL},
    )


def get_search_service(
    index: Annotated[
        chunk_index.ChunkIndex, fastapi.Depends(active_index.get_chunk_index)
    ],
) -> service.SearchService:
    return keyword_search.KeywordSearch(index)


@router.get(
    "/search",
    summary="Search documents by words, or by title",
)
async def search(
    search_service: Annotated[
        service.SearchService, fastapi.Depends(get_search_service)
    ],
    search_metrics: Annotated[SearchMetrics, fastapi.Depends(get_search_metrics)],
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
            le=_MAX_SECTIONS_PER_DOCUMENT,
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
    if (q is None) == (title is None):
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Give exactly one of q or title",
        )

    if group is not None and title is not None:
        raise fastapi.HTTPException(
            status_code=fastapi.status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="group is for word search (q) only",
        )

    if title is not None:
        with search_metrics.timed(Kind.TITLES):
            titles = await search_service.search_titles(
                service.TitleSearch(text=title, statuses=_STATUSES, limit=limit),
            )

        return schemas.TitleSearchResponse.from_model(titles)

    if group is Grouping.DOCUMENT:
        with search_metrics.timed(Kind.DOCUMENTS):
            return await _search_documents(
                search_service,
                service.DocumentSearch(
                    text=q or "",
                    statuses=_STATUSES,
                    tag=tag,
                    limit=limit,
                    offset=offset,
                    sections=sections,
                ),
            )

    with search_metrics.timed(Kind.WORDS):
        try:
            words = await search_service.search_words(
                service.WordSearch(
                    text=q or "",
                    statuses=_STATUSES,
                    tag=tag,
                    limit=limit,
                    offset=offset,
                ),
            )
        except service.TooManyMatchesError as e:
            return schemas.WordSearchResponse.too_many(e)

    return schemas.WordSearchResponse.from_model(words)


def get_match_finder(
    index: Annotated[
        chunk_index.ChunkIndex, fastapi.Depends(active_index.get_chunk_index)
    ],
    config: app_config.Config,
    client: s3.Client,
) -> document_matches.DocumentMatchFinder:
    return document_matches.DocumentMatchFinder(
        index,
        section_store.S3SectionStore(client, config.search_store_s3_bucket),
    )


@router.get(
    "/documents/{documentId}/matches",
    summary="Where words are in one document",
)
async def matches(
    finder: Annotated[
        document_matches.DocumentMatchFinder, fastapi.Depends(get_match_finder)
    ],
    search_metrics: Annotated[SearchMetrics, fastapi.Depends(get_search_metrics)],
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
