"""A log call's `event` holds only fields CDP's log pipeline keeps.

`fixtures/cdp_include_keys.json` is the allowlist from `@defra/cdp-log-pipeline`
0.1.0 (`src/config/include-keys.json`), the fields CDP keeps in OpenSearch. Keys
follow the pipeline's rules: `/` means nested, and `.` is part of the key name.
"""

import ast
import json
import logging
import pathlib
import uuid
from typing import TypeGuard

import ecs_logging
import pytest

from app.common import log_events
from app.internal_guidance.records import models

ROOT = pathlib.Path(__file__).parents[3]
CDP_INCLUDE_KEYS = frozenset(
    json.loads(
        (pathlib.Path(__file__).parent / "fixtures/cdp_include_keys.json").read_text()
    )
)

_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "error", "exception", "critical", "log"}
)


@pytest.fixture
def ecs_formatter() -> logging.Formatter:
    """The production formatter, as `logging.json` configures it."""
    config = json.loads((ROOT / "logging.json").read_text())
    options = {
        name: value
        for name, value in config["formatters"]["ecs"].items()
        if name not in {"()", "format"}
    }

    return ecs_logging.StdlibFormatter(**options)


def _record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        "app.test", logging.INFO, __file__, 1, "Applied %s", ("v-1",), None
    )
    record.__dict__.update(extra)

    return record


def _paths(document: dict[str, object], prefix: str = "") -> set[str]:
    """Each leaf's key as the pipeline names it: nested keys joined by `/`."""
    paths = set()

    for name, value in document.items():
        path = f"{prefix}{name}"

        if isinstance(value, dict):
            paths |= _paths(value, f"{path}/")
        else:
            paths.add(path)

    return paths


def _is_log_call(node: ast.AST) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _LOG_METHODS
    )


class TestEvent:
    def test_names_the_action_and_its_outcome(self):
        extra = log_events.event("version_applied")

        assert extra == {"event": {"action": "version_applied", "outcome": "success"}}

    def test_a_failure_has_the_failure_outcome(self):
        extra = log_events.failure("content_unreadable")

        assert extra["event"] == {
            "action": "content_unreadable",
            "outcome": "failure",
        }

    def test_writes_a_reference_and_a_reason_as_strings(self):
        extra = log_events.event(
            "version_skipped",
            reference=uuid.UUID(int=1),
            reason=models.DocumentStatus.PUBLISHED,
        )

        assert extra["event"] == {
            "action": "version_skipped",
            "outcome": "success",
            "reference": str(uuid.UUID(int=1)),
            "reason": "published",
        }

    def test_leaves_out_a_reference_and_a_reason_not_given(self):
        extra = log_events.event("index_build_checked", reference=None)

        assert "reference" not in extra["event"]
        assert "reason" not in extra["event"]


class TestWhatCdpKeeps:
    def test_every_field_an_event_adds_is_one_cdp_keeps(self, ecs_formatter):
        """Rendered as in production, so a field CDP would drop is caught here."""
        extra = log_events.failure("content_unreadable", reference="v-1", reason="x")

        plain = json.loads(ecs_formatter.format(_record()))
        with_event = json.loads(ecs_formatter.format(_record(**extra)))
        added = _paths(with_event) - _paths(plain)

        assert added == {
            "event/action",
            "event/outcome",
            "event/reference",
            "event/reason",
        }
        assert added <= CDP_INCLUDE_KEYS

    def test_every_log_call_in_app_takes_its_extra_from_log_events(self):
        """Any other `extra=` would add fields that CDP drops."""
        allowed = {"event", "failure"}
        found = []

        for path in (ROOT / "app").rglob("*.py"):
            if path.name == "log_utils.py":  # its uncaught-exception event is ECS's
                continue

            for node in ast.walk(ast.parse(path.read_text())):
                if not _is_log_call(node):
                    continue

                for keyword in node.keywords:
                    if keyword.arg != "extra":
                        continue

                    value = keyword.value
                    is_log_event = (
                        isinstance(value, ast.Call)
                        and isinstance(value.func, ast.Attribute)
                        and isinstance(value.func.value, ast.Name)
                        and value.func.value.id == "log_events"
                        and value.func.attr in allowed
                    )

                    if not is_log_event:
                        found.append(f"{path.relative_to(ROOT)}:{node.lineno}")

        assert found == []
