"""Times each search (`SearchDuration`), so neither the search service nor its
routes know about metrics: the routes' dependencies hand them a timed one.

Each search is sent twice: by `Kind`, and with no dimensions. Percentiles of
separate series can't be combined, so a time across every kind needs a series of
its own. A search that raises (too many matches) or finds no document is not
timed.
"""

import enum
import time

from app.common import metrics
from app.internal_guidance.records import ids, models
from app.internal_guidance.search import document_matches, service

DURATION_METRIC = "SearchDuration"


class Kind(enum.StrEnum):
    """Which search was made: the `Kind` dimension."""

    WORDS = "words"
    DOCUMENTS = "documents"
    TITLES = "titles"
    MATCHES = "matches"


class MeasuredSearch:
    """A `SearchService` that times each search it passes on."""

    def __init__(self, search: service.SearchService) -> None:
        self._search = search

    async def search_words(self, request: service.WordSearch) -> service.WordResults:
        started = time.perf_counter()

        results = await self._search.search_words(request)

        await _send(Kind.WORDS, started)

        return results

    async def search_documents(
        self, request: service.DocumentSearch
    ) -> service.DocumentResults:
        started = time.perf_counter()

        results = await self._search.search_documents(request)

        await _send(Kind.DOCUMENTS, started)

        return results

    async def search_titles(self, request: service.TitleSearch) -> service.TitleResults:
        started = time.perf_counter()

        results = await self._search.search_titles(request)

        await _send(Kind.TITLES, started)

        return results


class MeasuredMatchFinder:
    """A `MatchFinder` that times each document it finds matches in."""

    def __init__(self, finder: document_matches.MatchFinder) -> None:
        self._finder = finder

    async def matches_in(
        self,
        document_id: ids.DocumentId,
        text: str,
        statuses: frozenset[models.DocumentStatus],
    ) -> service.DocumentMatches | None:
        started = time.perf_counter()

        found = await self._finder.matches_in(document_id, text, statuses)

        if found is not None:
            await _send(Kind.MATCHES, started)

        return found


async def _send(kind: Kind, started: float) -> None:
    elapsed = (time.perf_counter() - started) * 1000

    await metrics.millis(DURATION_METRIC, elapsed, {"Kind": kind})
    await metrics.millis(DURATION_METRIC, elapsed)
