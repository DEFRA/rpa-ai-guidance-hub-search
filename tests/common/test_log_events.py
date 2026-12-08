import uuid

import pytest

from app.common import log_events


class TestEvent:
    def test_names_the_event_and_keeps_the_fields_beside_it(self):
        extra = log_events.event("version_applied", total=3)

        assert extra == {
            "event": {"type": "version_applied", "outcome": "success"},
            "total": 3,
        }

    def test_a_failure_has_the_failure_outcome(self):
        extra = log_events.failure("version_failed", reason="gone")

        assert extra["event"] == {"type": "version_failed", "outcome": "failure"}

    def test_makes_values_plain_for_json(self):
        document_id = uuid.uuid4()

        extra = log_events.event(
            "t", document_id=document_id, hits=[{"id": document_id}], things={1, 2}
        )

        assert extra["document_id"] == str(document_id)
        assert extra["hits"] == [{"id": str(document_id)}]
        assert sorted(extra["things"]) == [1, 2]  # type: ignore[arg-type]

    def test_a_field_may_be_called_event_type(self):
        extra = log_events.event("t", event_type="guide-version-published")

        assert extra["event_type"] == "guide-version-published"

    @pytest.mark.parametrize("name", ["message", "name", "args", "event"])
    def test_refuses_a_field_logging_would_reject(self, name):
        with pytest.raises(ValueError, match="reserved"):
            log_events.event("t", **{name: 1})


class TestReference:
    def test_reference_is_written_as_event_reference(self) -> None:
        extra = log_events.event("build_served", reference=uuid.UUID(int=1))

        assert extra["event"] == {
            "type": "build_served",
            "outcome": "success",
            "reference": str(uuid.UUID(int=1)),
        }
