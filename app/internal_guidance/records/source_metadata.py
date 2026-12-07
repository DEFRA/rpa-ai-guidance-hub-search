"""What the CMS says about a guide beyond its title and content.

The canonical header carries it (`DocumentHeader.source`), so every stored
version keeps what the CMS knew. A future document type keeps its own source's
details in its own domain.

Stored keys are snake_case. Readers ignore unknown keys, so changes must be additive.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from app.internal_guidance.records import fields


@dataclasses.dataclass(frozen=True)
class GuideMetadata:
    """A guide's details as the CMS API records them; every field may be absent.

    `version_number` is the author's (`major.minor`, as SharePoint numbers the
    Word document). The rest is what the authoring journey collected about who
    and what the guide is for.
    """

    version_number: str | None = None
    schemes: tuple[str, ...] = ()
    scheme_year: int | None = None
    systems: tuple[str, ...] = ()
    audience: tuple[str, ...] = ()
    guidance_types: tuple[str, ...] = ()
    owner: str | None = None

    @classmethod
    def empty(cls) -> GuideMetadata:
        return cls()

    def to_record(self) -> dict[str, Any]:
        return {
            "version_number": self.version_number,
            "schemes": list(self.schemes),
            "scheme_year": self.scheme_year,
            "systems": list(self.systems),
            "audience": list(self.audience),
            "guidance_types": list(self.guidance_types),
            "owner": self.owner,
        }

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> GuideMetadata:
        return cls(
            version_number=fields.optional_text(
                record.get("version_number"), "version_number"
            ),
            schemes=fields.texts(record.get("schemes", []), "schemes"),
            scheme_year=fields.optional_integer(
                record.get("scheme_year"), "scheme_year"
            ),
            systems=fields.texts(record.get("systems", []), "systems"),
            audience=fields.texts(record.get("audience", []), "audience"),
            guidance_types=fields.texts(
                record.get("guidance_types", []), "guidance_types"
            ),
            owner=fields.optional_text(record.get("owner"), "owner"),
        )


def of(record: Mapping[str, Any] | None) -> GuideMetadata:
    """The stored metadata; no record reads as empty."""
    if record is None:
        return GuideMetadata.empty()

    return GuideMetadata.from_record(fields.mapping(record, "source"))
