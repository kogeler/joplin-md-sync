"""Rebuild note versions from the diff-match-patch chains Joplin stores."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from joplin_md_sync.errors import ApiError

REVISION_FIELDS = (
    "id,parent_id,item_type,item_id,item_updated_time,title_diff,body_diff,"
    "metadata_diff,encryption_applied"
)
CODE_REVISION_UNREADABLE = "REVISION_UNREADABLE"


def _unreadable(revision_id: object, reason: str) -> ApiError:
    return ApiError(
        f"revision {revision_id} cannot be rebuilt: {reason}",
        status=422,
        code=CODE_REVISION_UNREADABLE,
    )


def _to_units(text: str) -> str:
    """Split astral characters into surrogates: JavaScript offsets count UTF-16 units."""
    raw = text.encode("utf-16-le", "surrogatepass")
    return "".join(
        chr(int.from_bytes(raw[index : index + 2], "little")) for index in range(0, len(raw), 2)
    )


def _from_units(text: str) -> str:
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def apply_text_patch(units: str, patch: str) -> str:
    """Apply one serialized patch to text held as UTF-16 units."""
    for hunk in json.loads(patch) if patch else []:
        pieces = [(int(kind), _to_units(text)) for kind, text in hunk["diffs"]]
        before = "".join(text for kind, text in pieces if kind <= 0)
        after = "".join(text for kind, text in pieces if kind >= 0)
        start = int(hunk["start2"])
        if units[start : start + len(before)] != before:
            raise ValueError("a patch does not match the preceding version")
        units = units[:start] + after + units[start + len(before) :]
    return units


def rebuild_revision(
    revision: dict[str, Any], load: Callable[[str], dict[str, Any] | None]
) -> dict[str, Any]:
    """Return title, body, and metadata of a note as saved in one revision."""
    chain = [revision]
    seen = {str(revision.get("id") or "")}
    while parent_id := str(chain[-1].get("parent_id") or ""):
        parent = load(parent_id) if parent_id not in seen else None
        if parent is None:
            raise _unreadable(revision.get("id"), f"its base {parent_id} is missing")
        seen.add(parent_id)
        chain.append(parent)
    title = body = ""
    metadata: dict[str, Any] = {}
    for item in reversed(chain):
        if item.get("encryption_applied"):
            raise _unreadable(item.get("id"), "it is still encrypted")
        try:
            title = apply_text_patch(title, str(item.get("title_diff") or ""))
            body = apply_text_patch(body, str(item.get("body_diff") or ""))
            # Joplin itself tolerates raw line breaks in stored metadata patches.
            raw = str(item.get("metadata_diff") or "{}").replace("\n", "").replace("\r", "")
            changes = json.loads(raw)
            metadata.update(changes.get("new") or {})
            for name in changes.get("deleted") or []:
                metadata.pop(name, None)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise _unreadable(item.get("id"), str(exc) or type(exc).__name__) from None
    return {"title": _from_units(title), "body": _from_units(body), "metadata": metadata}
