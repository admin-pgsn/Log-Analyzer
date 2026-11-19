"""D3-01: tower version history planning (plan section 5.4, "How tower history is maintained").

Pure functions, no I/O. Given the stored versions of one logical tower and an incoming row,
decide what the import must do. The database exclusion constraint (DR-09, PROPOSED) remains
the final guard against overlapping validity; this module never relies on it.

Rules from the plan:

- no version exists                           -> ``initial`` from ``effective_from``
- open version, identical attributes          -> ``unchanged`` (nothing written)
- open version, attributes differ, later date -> close it at ``effective_from``; ``update``
- ``effective_from`` <= open ``valid_from``   -> row error ``validity_conflict`` (DR-10)
- retirement row                              -> close the open version; no new version

Cases the plan does not define are rejected (fail closed) and listed as open points in
docs/D3_01_SUBMISSION.md: retiring a tower without an open version (``no_open_version``)
and a new row for a tower whose versions are all closed (``reactivation_not_supported``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

ActionKind = Literal["initial", "unchanged", "update", "retirement", "error"]


class TowerHistoryError(ValueError):
    """Stored history is inconsistent (must not happen when the database guards it)."""


@dataclass(frozen=True)
class StoredVersion:
    tower_version_id: str
    valid_from: datetime
    valid_to: datetime | None
    attributes: Mapping[str, object]


@dataclass(frozen=True)
class HistoryAction:
    kind: ActionKind
    close_version_id: str | None = None
    close_at: datetime | None = None
    new_valid_from: datetime | None = None
    supersedes_version_id: str | None = None
    error_code: str | None = None


def _require_offset(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must carry an explicit UTC offset")


def _open_version(versions: Sequence[StoredVersion]) -> StoredVersion | None:
    open_versions = [v for v in versions if v.valid_to is None]
    if len(open_versions) > 1:
        raise TowerHistoryError("more than one open version")
    ordered = sorted(versions, key=lambda v: v.valid_from)
    for earlier, later in zip(ordered, ordered[1:], strict=False):
        if earlier.valid_to is None or earlier.valid_to > later.valid_from:
            raise TowerHistoryError("overlapping versions")
    return open_versions[0] if open_versions else None


def plan_version_change(
    versions: Sequence[StoredVersion],
    attributes: Mapping[str, object],
    effective_from: datetime,
    *,
    retire: bool = False,
) -> HistoryAction:
    """Decide the history action for one logical tower."""
    _require_offset(effective_from, "effective_from")
    for v in versions:
        _require_offset(v.valid_from, "valid_from")
        if v.valid_to is not None:
            _require_offset(v.valid_to, "valid_to")

    current = _open_version(versions)

    if current is None:
        if retire:
            return HistoryAction("error", error_code="no_open_version")
        if versions:
            return HistoryAction("error", error_code="reactivation_not_supported")
        return HistoryAction("initial", new_valid_from=effective_from)

    if effective_from <= current.valid_from:
        return HistoryAction("error", error_code="validity_conflict")

    if retire:
        return HistoryAction(
            "retirement", close_version_id=current.tower_version_id, close_at=effective_from
        )

    if dict(current.attributes) == dict(attributes):
        return HistoryAction("unchanged")

    return HistoryAction(
        "update",
        close_version_id=current.tower_version_id,
        close_at=effective_from,
        new_valid_from=effective_from,
        supersedes_version_id=current.tower_version_id,
    )


def batch_counts(actions: Sequence[HistoryAction]) -> dict[str, int]:
    """Counts for ``tower_import_batch`` (new versions, closed versions, unchanged, errors)."""
    kinds = [a.kind for a in actions]
    return {
        "new_versions": kinds.count("initial") + kinds.count("update"),
        "closed_versions": kinds.count("update") + kinds.count("retirement"),
        "unchanged": kinds.count("unchanged"),
        "errors": kinds.count("error"),
    }
