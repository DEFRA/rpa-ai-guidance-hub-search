"""Each search is timed by kind and across kinds, without the search knowing."""

import uuid

import pytest

from app.entrypoints.http import search_metrics
from app.internal_guidance.records import ids, models
from app.internal_guidance.search import service

STATUSES = frozenset({models.DocumentStatus.PUBLISHED})


@pytest.fixture
def millis(mocker):
    return mocker.patch("app.common.metrics.millis")


class FakeSearch:
    def __init__(self, error=None):
        self._error = error

    async def search_words(self, _request):
        return self._answer("words")

    async def search_documents(self, _request):
        return self._answer("documents")

    async def search_titles(self, _request):
        return self._answer("titles")

    def _answer(self, kind):
        if self._error is not None:
            raise self._error

        return kind


class FakeFinder:
    def __init__(self, found):
        self._found = found

    async def matches_in(self, _document_id, _text, _statuses):
        return self._found


def _assert_sent(millis, kind):
    assert [c.args[0] for c in millis.call_args_list] == [
        search_metrics.DURATION_METRIC,
        search_metrics.DURATION_METRIC,
    ]
    by_kind, across_kinds = millis.call_args_list
    assert by_kind.args[1] >= 0
    assert by_kind.args[2] == {"Kind": kind}
    assert len(across_kinds.args) == 2
    assert across_kinds.args[1] == by_kind.args[1]


class TestMeasuredSearch:
    @pytest.mark.parametrize(
        ("method", "request_", "kind"),
        [
            ("search_words", service.WordSearch("land", STATUSES), "words"),
            ("search_documents", service.DocumentSearch("land", STATUSES), "documents"),
            ("search_titles", service.TitleSearch("land", STATUSES), "titles"),
        ],
    )
    async def test_times_each_search_by_kind_and_across_kinds(
        self, millis, method, request_, kind
    ):
        subject = search_metrics.MeasuredSearch(FakeSearch())

        results = await getattr(subject, method)(request_)

        assert results == kind
        _assert_sent(millis, kind)

    async def test_does_not_time_a_search_that_raises(self, millis):
        error = service.TooManyMatchesError("q-1", 5000)
        subject = search_metrics.MeasuredSearch(FakeSearch(error))

        with pytest.raises(service.TooManyMatchesError):
            await subject.search_words(service.WordSearch("land", STATUSES))

        millis.assert_not_called()


class TestMeasuredMatchFinder:
    async def test_times_the_matches_found(self, millis):
        found = object()
        subject = search_metrics.MeasuredMatchFinder(FakeFinder(found))

        result = await subject.matches_in(
            ids.DocumentId(uuid.uuid7()), "land", STATUSES
        )

        assert result is found
        _assert_sent(millis, "matches")

    async def test_does_not_time_a_document_with_nothing_indexed(self, millis):
        subject = search_metrics.MeasuredMatchFinder(FakeFinder(None))

        result = await subject.matches_in(
            ids.DocumentId(uuid.uuid7()), "land", STATUSES
        )

        assert result is None
        millis.assert_not_called()
