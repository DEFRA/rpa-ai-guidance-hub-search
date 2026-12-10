"""The ECS `event` of a log call, passed as `extra=`.

CDP's log pipeline keeps only an allowlisted set of fields and drops the rest, so a
field of our own never reaches OpenSearch. What an investigator needs goes in the
message, as `%s` arguments, and the event names what happened, so the lines can be
grouped and counted by `event.action` whatever their message:

    logger.info(
        "Applied %s version %s",
        document_id,
        version_id,
        extra=log_events.event("version_applied", reference=version_id),
    )

Only these allowlisted `event` fields are written: `action` (our name for what
happened: ECS allows only its own values in `event.type`, as `log_utils` says),
`outcome`, `reference` (the id the event is about) and `reason` (why it failed or
was skipped). Values are made strings here, as the formatter would otherwise write
a `UUID` as its `repr`.
"""

import enum

SUCCESS = "success"
FAILURE = "failure"


def event(
    action: str,
    /,
    *,
    outcome: str = SUCCESS,
    reference: object = None,
    reason: object = None,
) -> dict[str, object]:
    """`extra=` for a log call: `event.action` and `event.outcome`, and `reference`
    and `reason` when given.

    Never put what a person typed in `reference` or `reason`.
    """
    ecs_event: dict[str, object] = {"action": action, "outcome": outcome}

    if reference is not None:
        ecs_event["reference"] = _plain(reference)

    if reason is not None:
        ecs_event["reason"] = _plain(reason)

    return {"event": ecs_event}


def failure(
    action: str, /, *, reference: object = None, reason: object = None
) -> dict[str, object]:
    """`event` with `outcome` of `failure`; log it with `exception` or `exc_info`."""
    return event(action, outcome=FAILURE, reference=reference, reason=reason)


def _plain(value: object) -> str:
    if isinstance(value, enum.Enum):
        return _plain(value.value)

    return str(value)
