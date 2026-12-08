"""Structured data for log calls, passed as `extra=`.

A log message is a short, fixed sentence, so it can be grouped and counted in
OpenSearch; what an investigator needs to follow one occurrence goes in fields:

    logger.info("Applied version", extra=log_events.event("version_applied", ...))

`event.type` and `event.outcome` are ECS fields; the rest are top level, as the
ECS formatter writes `extra`. Values are made JSON-plain here (ids as strings),
as the formatter would otherwise write a `UUID` as its `repr`.
"""

import enum
import logging
import uuid
from collections.abc import Mapping, Sequence

_RESERVED = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
    "event",
}


def event(
    event_type: str,
    /,
    *,
    outcome: str = "success",
    reference: object = None,
    **fields: object,
) -> dict[str, object]:
    """`extra=` for a log call: `event.type`, `event.outcome` and `fields`.

    Never put what a person typed in `fields`.
    """
    clashes = _RESERVED & fields.keys()

    if clashes:
        msg = f"reserved log field names: {sorted(clashes)}"
        raise ValueError(msg)

    ecs_event: dict[str, object] = {"type": event_type, "outcome": outcome}

    if reference is not None:
        # CDP's log pipeline keeps only allowlisted ECS keys; this is one.
        ecs_event["reference"] = _plain(reference)

    return {
        "event": ecs_event,
        **{name: _plain(value) for name, value in fields.items()},
    }


def failure(
    event_type: str, /, reference: object = None, **fields: object
) -> dict[str, object]:
    """`event` with `outcome` of `failure`; log it with `exception` or `exc_info`."""
    return event(event_type, outcome="failure", reference=reference, **fields)


def _plain(value: object) -> object:
    match value:
        case uuid.UUID():
            return str(value)
        case enum.Enum():
            return _plain(value.value)
        case str() | int() | float() | bool() | None:
            return value
        case Mapping():
            return {str(key): _plain(item) for key, item in value.items()}
        case Sequence() | set() | frozenset():
            return [_plain(item) for item in value]
        case _:
            return str(value)
