"""Joplin note operations shared by every MCP transport."""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import re
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, NoReturn

from joplin_md_sync.api import JoplinClient
from joplin_md_sync.errors import ApiError, AuthError, NoteLockedError
from joplin_md_sync.note_text import (
    NoteTextError,
    edit_body,
    note_outline,
    resolve_section,
    search_excerpt,
)
from joplin_md_sync.revisions import REVISION_FIELDS, rebuild_revision

ClientFactory = Callable[[], JoplinClient]


class ToolServiceError(Exception):
    """Expected tool failure with a stable, client-visible classification."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool = False,
        details: object = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = details


_TEXT_FIELDS = frozenset(
    {
        "title",
        "body",
        "body_html",
        "base_url",
        "image_data_url",
        "crop_rect",
        "parent_id",
        "author",
        "source_url",
        "source",
        "source_application",
        "application_data",
        "user_data",
    }
)
_INTEGER_FIELDS = frozenset(
    {
        "todo_due",
        "todo_completed",
        "user_created_time",
        "user_updated_time",
        "markup_language",
    }
)
_NUMBER_FIELDS = frozenset({"latitude", "longitude", "altitude", "order"})
_BOOLEAN_FIELDS = frozenset({"is_todo"})
_EDITABLE_FIELDS = _TEXT_FIELDS | _INTEGER_FIELDS | _NUMBER_FIELDS | _BOOLEAN_FIELDS
_NOTEBOOK_EDITABLE_FIELDS = frozenset(
    {"title", "parent_id", "icon", "user_created_time", "user_updated_time"}
)
_NOTE_EDIT_ARGUMENTS = frozenset({"append", "prepend", "replace_text", "add_tags", "remove_tags"})
_NOTE_LIST_ARGUMENTS = frozenset(
    {"limit", "page", "order_by", "order_dir", "include_deleted", "include_conflicts"}
)
_NOTE_ORDER_FIELDS = frozenset({"id", "title", "created_time", "updated_time"})
_MAX_RESOURCE_BYTES = 10 * 1024 * 1024
# Base64 adds a third, which keeps one image within 5 MB of model input.
_MAX_IMAGE_BYTES = 3_750_000
_MAX_BATCH_NOTES = 20
_CHANGE_TYPES = {1: "created", 2: "updated", 3: "deleted"}
DEFAULT_BATCH_CHARS = 20_000


class ToolPayload(dict[str, Any]):
    """A structured tool result with extra MCP content blocks beside its JSON text."""

    def __init__(self, data: Mapping[str, Any], *, content: tuple[dict[str, Any], ...]) -> None:
        super().__init__(data)
        self.content = content


def _image_mime(data: bytes) -> str | None:
    """Detect image formats that assistants can view, regardless of the stored MIME."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class JoplinMcpService:
    """Validated Joplin entity operations with bounded availability waits."""

    def __init__(
        self,
        client_factory: ClientFactory,
        *,
        availability_timeout: float = 10.0,
        retry_delay: float = 1.0,
    ) -> None:
        if availability_timeout < 0:
            raise ValueError("availability_timeout must be non-negative")
        if retry_delay <= 0:
            raise ValueError("retry_delay must be positive")
        self._client_factory = client_factory
        self._availability_timeout = availability_timeout
        self._retry_delay = retry_delay
        self._create_lock = threading.RLock()
        self._body_lock = threading.Lock()

    def _client_when_available(self) -> JoplinClient:
        deadline = time.monotonic() + self._availability_timeout
        last_error: ApiError | None = None
        while True:
            try:
                client = self._client_factory()
                if client.ping():
                    return client
                last_error = ApiError("Joplin API returned an unexpected ping response")
            except AuthError:
                raise
            except ApiError as exc:
                last_error = exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                assert last_error is not None
                raise last_error
            time.sleep(min(self._retry_delay, remaining))

    @staticmethod
    def _item_id(value: object, *, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ToolServiceError(f"{name} must be a non-empty string", code="INVALID_ARGUMENT")
        return value.strip()

    @classmethod
    def _note_id(cls, value: object) -> str:
        return cls._item_id(value, name="note_id")

    @classmethod
    def _notebook_id(cls, value: object) -> str:
        return cls._item_id(value, name="notebook_id")

    @classmethod
    def _tag_id(cls, value: object) -> str:
        return cls._item_id(value, name="tag_id")

    @classmethod
    def _resource_id(cls, value: object) -> str:
        return cls._item_id(value, name="resource_id")

    @staticmethod
    def _reject_unknown(arguments: Mapping[str, object], allowed: set[str]) -> None:
        unknown = set(arguments) - allowed
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )

    @staticmethod
    def _nonempty_text(value: object, *, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ToolServiceError(f"{name} must be a non-empty string", code="INVALID_ARGUMENT")
        return value.strip()

    @staticmethod
    def _name_key(value: object) -> str:
        """Canonical key for user-visible Joplin object names."""

        return unicodedata.normalize("NFC", str(value or "").strip().casefold())

    @classmethod
    def _named_notebooks(
        cls, client: JoplinClient, *, title: str, parent_id: str
    ) -> list[dict[str, Any]]:
        title_key = cls._name_key(title)
        return [
            folder
            for folder in client.list_folders(include_deleted=True)
            if str(folder.get("parent_id") or "") == parent_id
            and cls._name_key(folder.get("title")) == title_key
        ]

    @classmethod
    def _named_notes(
        cls, client: JoplinClient, *, title: str, parent_id: str
    ) -> list[dict[str, Any]]:
        title_key = cls._name_key(title)
        return [
            note
            for note in client.list_folder_notes(
                parent_id,
                include_deleted=True,
                include_conflicts=True,
            )
            if cls._name_key(note.get("title")) == title_key
        ]

    @staticmethod
    def _raise_already_exists(
        object_type: str,
        matches: list[dict[str, Any]],
        *,
        identity: dict[str, object],
        update_tool: str,
    ) -> NoReturn:
        existing_ids = sorted(
            str(item.get("id") or "") for item in matches if str(item.get("id") or "")
        )
        identifier_label = "id" if len(existing_ids) == 1 else "ids"
        identifier = existing_ids[0] if len(existing_ids) == 1 else ", ".join(existing_ids)
        message = (
            f"{object_type} already exists for the requested identity"
            f" ({identifier_label}: {identifier}); use {update_tool} instead"
        )
        details: dict[str, object] = {
            "object_type": object_type,
            "identity": identity,
            "existing_ids": existing_ids,
            "recommended_tool": update_tool,
        }
        if len(existing_ids) == 1:
            details["existing_id"] = existing_ids[0]
        deleted_ids = sorted(
            str(item.get("id") or "")
            for item in matches
            if item.get("deleted_time") and str(item.get("id") or "")
        )
        if deleted_ids:
            details["deleted_ids"] = deleted_ids
        raise ToolServiceError(
            message,
            code=f"{object_type.upper()}_ALREADY_EXISTS",
            details=details,
        )

    @staticmethod
    def _folder_icon(value: object) -> str:
        if not isinstance(value, str):
            raise ToolServiceError("icon must be a string", code="INVALID_ARGUMENT")
        if not value:
            return ""
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            raise ToolServiceError(
                "icon must be a JSON-serialized Joplin FolderIcon object",
                code="INVALID_ARGUMENT",
            ) from None
        if not isinstance(parsed, dict) or any(not isinstance(key, str) for key in parsed):
            raise ToolServiceError("icon must encode one JSON object", code="INVALID_ARGUMENT")
        allowed = {"type", "emoji", "name", "dataUrl"}
        unknown = set(parsed) - allowed
        if unknown:
            raise ToolServiceError(
                f"icon contains unsupported field(s): {', '.join(sorted(unknown))}",
                code="INVALID_ARGUMENT",
            )
        icon_type = parsed.get("type")
        if (
            isinstance(icon_type, bool)
            or not isinstance(icon_type, int)
            or icon_type not in {1, 2, 3}
        ):
            raise ToolServiceError(
                "icon.type must be 1 (emoji), 2 (data URL), or 3 (Font Awesome)",
                code="INVALID_ARGUMENT",
            )
        normalized: dict[str, object] = {"type": icon_type}
        for field in ("emoji", "name", "dataUrl"):
            field_value = parsed.get(field, "")
            if not isinstance(field_value, str):
                raise ToolServiceError(f"icon.{field} must be a string", code="INVALID_ARGUMENT")
            normalized[field] = field_value
        required_field = {1: "emoji", 2: "dataUrl", 3: "name"}[icon_type]
        if not str(normalized[required_field]).strip():
            raise ToolServiceError(
                f"icon.{required_field} must be non-empty for icon.type {icon_type}",
                code="INVALID_ARGUMENT",
            )
        return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _limit(value: object, *, default: int = 100) -> int:
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
            raise ToolServiceError(
                "limit must be an integer between 1 and 100", code="INVALID_ARGUMENT"
            )
        return value

    @staticmethod
    def _integer(value: object, *, name: str, default: int, minimum: int) -> int:
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ToolServiceError(
                f"{name} must be an integer of at least {minimum}", code="INVALID_ARGUMENT"
            )
        return value

    @classmethod
    def _page(cls, value: object) -> int:
        return cls._integer(value, name="page", default=1, minimum=1)

    @staticmethod
    def _note_order(arguments: Mapping[str, object]) -> tuple[str, str]:
        order_by = arguments.get("order_by", "id")
        order_dir = arguments.get("order_dir", "asc")
        if not isinstance(order_by, str) or order_by not in _NOTE_ORDER_FIELDS:
            raise ToolServiceError(
                f"order_by must be one of {', '.join(sorted(_NOTE_ORDER_FIELDS))}",
                code="INVALID_ARGUMENT",
            )
        if order_dir not in ("asc", "desc"):
            raise ToolServiceError("order_dir must be asc or desc", code="INVALID_ARGUMENT")
        return order_by, str(order_dir).upper()

    @staticmethod
    def _listing(
        name: str, items: list[dict[str, Any]], *, limit: int, page: int, has_more: bool
    ) -> dict[str, Any]:
        return {
            name: items,
            "count": len(items),
            "limit": limit,
            "page": page,
            "has_more": has_more,
        }

    @classmethod
    def _slice(
        cls, name: str, items: list[dict[str, Any]], *, limit: int, page: int
    ) -> dict[str, Any]:
        end = page * limit
        return cls._listing(
            name, items[end - limit : end], limit=limit, page=page, has_more=len(items) > end
        )

    @staticmethod
    def _text_window(text: str, *, offset: int, max_chars: int | None) -> dict[str, Any]:
        end = len(text) if max_chars is None else min(len(text), offset + max_chars)
        part = text[offset:end]
        return {
            "text": part,
            "total_chars": len(text),
            "offset": offset,
            "returned_chars": len(part),
            "has_more": end < len(text),
        }

    @classmethod
    def _window_arguments(cls, arguments: Mapping[str, object]) -> tuple[int, int | None]:
        offset = cls._integer(arguments.get("offset"), name="offset", default=0, minimum=0)
        if arguments.get("max_chars") is None:
            return offset, None
        return offset, cls._integer(arguments["max_chars"], name="max_chars", default=0, minimum=1)

    @staticmethod
    def _boolean(value: object, *, name: str, default: bool = False) -> bool:
        if value is None:
            return default
        if not isinstance(value, bool):
            raise ToolServiceError(f"{name} must be a boolean", code="INVALID_ARGUMENT")
        return value

    @staticmethod
    def _tags(value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ToolServiceError("tags must be an array of strings", code="INVALID_ARGUMENT")
        titles = (unicodedata.normalize("NFC", item.strip()) for item in value)
        return tuple(dict.fromkeys(title for title in titles if title))

    @staticmethod
    def _editable_fields(arguments: Mapping[str, object]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        unknown = set(arguments) - _EDITABLE_FIELDS - {"note_id", "tags"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}",
                code="INVALID_ARGUMENT",
            )
        for key in _TEXT_FIELDS:
            if key in arguments:
                value = arguments[key]
                if not isinstance(value, str):
                    raise ToolServiceError(f"{key} must be a string", code="INVALID_ARGUMENT")
                fields[key] = value
        for key in _INTEGER_FIELDS:
            if key in arguments:
                value = arguments[key]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ToolServiceError(
                        f"{key} must be a non-negative integer", code="INVALID_ARGUMENT"
                    )
                fields[key] = value
        for key in _NUMBER_FIELDS:
            if key in arguments:
                value = arguments[key]
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise ToolServiceError(f"{key} must be a number", code="INVALID_ARGUMENT")
                fields[key] = value
        for key in _BOOLEAN_FIELDS:
            if key in arguments:
                value = arguments[key]
                if not isinstance(value, bool):
                    raise ToolServiceError(f"{key} must be a boolean", code="INVALID_ARGUMENT")
                fields[key] = int(value)
        return fields

    @staticmethod
    def _require_note(
        client: JoplinClient, note_id: str, *, need_body: bool = False
    ) -> dict[str, Any]:
        """Load a note; a locked one comes without its body unless that is needed."""
        fields = JoplinClient.NOTE_METADATA_FIELDS
        try:
            note = client.get_note(note_id, include_deleted=True, fields=fields)
        except NoteLockedError:
            if need_body:
                raise
            readable = ",".join(name for name in fields.split(",") if name != "body")
            note = client.get_note(note_id, include_deleted=True, fields=readable)
            if note is not None:
                note["is_locked"] = 1
        if note is None:
            raise ToolServiceError(
                f"note not found: {note_id}", code="NOTE_NOT_FOUND", details={"note_id": note_id}
            )
        return note

    @staticmethod
    def _require_notebook(client: JoplinClient, notebook_id: str) -> dict[str, Any]:
        notebook = client.get_folder(notebook_id, include_deleted=True)
        if notebook is None:
            raise ToolServiceError(
                f"notebook not found: {notebook_id}",
                code="NOTEBOOK_NOT_FOUND",
                details={"notebook_id": notebook_id},
            )
        return notebook

    @staticmethod
    def _require_tag(client: JoplinClient, tag_id: str) -> dict[str, Any]:
        tag = client.get_tag(tag_id)
        if tag is None:
            raise ToolServiceError(
                f"tag not found: {tag_id}",
                code="TAG_NOT_FOUND",
                details={"tag_id": tag_id},
            )
        return tag

    @staticmethod
    def _require_resource(client: JoplinClient, resource_id: str) -> dict[str, Any]:
        resource = client.get_resource(resource_id)
        if resource is None:
            raise ToolServiceError(
                f"resource not found: {resource_id}",
                code="RESOURCE_NOT_FOUND",
                details={"resource_id": resource_id},
            )
        return resource

    @staticmethod
    def _resource_data(value: object) -> bytes:
        if not isinstance(value, str) or not value:
            raise ToolServiceError(
                "content_base64 must be a non-empty base64 string", code="INVALID_ARGUMENT"
            )
        try:
            data = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ToolServiceError(
                "content_base64 is not valid base64", code="INVALID_ARGUMENT"
            ) from None
        if len(data) > _MAX_RESOURCE_BYTES:
            raise ToolServiceError(
                f"decoded resource exceeds {_MAX_RESOURCE_BYTES} bytes",
                code="RESOURCE_TOO_LARGE",
                details={"max_bytes": _MAX_RESOURCE_BYTES, "actual_bytes": len(data)},
            )
        return data

    @classmethod
    def _attachment_specs(cls, value: object) -> list[dict[str, Any]]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ToolServiceError("attachments must be an array", code="INVALID_ARGUMENT")
        attachments: list[dict[str, Any]] = []
        for index, item in enumerate(value):
            if not isinstance(item, dict) or any(not isinstance(key, str) for key in item):
                raise ToolServiceError(
                    f"attachments[{index}] must be an object", code="INVALID_ARGUMENT"
                )
            unknown = set(item) - {"filename", "mime", "title", "alt_text", "content_base64"}
            if unknown:
                raise ToolServiceError(
                    f"attachments[{index}] unsupported field(s): {', '.join(sorted(unknown))}",
                    code="INVALID_ARGUMENT",
                )
            filename = cls._nonempty_text(
                item.get("filename"), name=f"attachments[{index}].filename"
            )
            mime = cls._nonempty_text(item.get("mime"), name=f"attachments[{index}].mime")
            if any(character in filename for character in "\r\n") or any(
                character in mime for character in "\r\n"
            ):
                raise ToolServiceError(
                    f"attachments[{index}] filename and mime cannot contain newlines",
                    code="INVALID_ARGUMENT",
                )
            title_value = item.get("title")
            alt_value = item.get("alt_text")
            if title_value is not None and not isinstance(title_value, str):
                raise ToolServiceError(
                    f"attachments[{index}].title must be a string", code="INVALID_ARGUMENT"
                )
            if alt_value is not None and not isinstance(alt_value, str):
                raise ToolServiceError(
                    f"attachments[{index}].alt_text must be a string", code="INVALID_ARGUMENT"
                )
            attachments.append(
                {
                    "filename": filename,
                    "mime": mime,
                    "title": title_value.strip() if isinstance(title_value, str) else filename,
                    "alt_text": alt_value if isinstance(alt_value, str) else filename,
                    "data": cls._resource_data(item.get("content_base64")),
                }
            )
        return attachments

    @staticmethod
    def _enrich_note(client: JoplinClient, note: Mapping[str, Any]) -> dict[str, Any]:
        note_id = str(note.get("id") or "")
        parent_id = str(note.get("parent_id") or "")
        tags = sorted(
            str(tag.get("title") or "")
            for tag in client.list_note_tags(note_id)
            if tag.get("title")
        )
        notebook = client.get_folder(parent_id) if parent_id else None
        metadata = {key: value for key, value in note.items() if key not in {"id", "title", "body"}}
        metadata["tags"] = tags
        metadata["notebook"] = notebook
        metadata["resources"] = [] if note.get("is_locked") else client.list_note_resources(note_id)
        return {
            "id": note_id,
            "title": str(note.get("title") or ""),
            "body": str(note.get("body") or ""),
            "metadata": metadata,
        }

    @staticmethod
    def _set_tags(
        client: JoplinClient,
        note_id: str,
        requested: tuple[str, ...] | None,
        *,
        add: tuple[str, ...] = (),
        remove: tuple[str, ...] = (),
    ) -> None:
        """Replace the tag set, or adjust the current one when none is requested.

        An exact title wins; otherwise titles match without regard to case, and
        a new tag keeps the given case. Joplin itself folds only ASCII case, so
        titles such as "Проект" and "проект" can be two separate tags.
        """
        attached = [tag for tag in client.list_note_tags(note_id) if tag.get("id")]
        wanted = add if requested is None else requested
        known = [*attached, *client.list_tags()] if wanted else []
        target: list[str] = []
        for title in wanted:
            tag = JoplinMcpService._matching_tag(known, title)
            if tag is None:
                tag = client.create_tag(title)
                known.append({**tag, "title": title})
            tag_id = str(tag.get("id") or "")
            if not tag_id:
                raise ToolServiceError(
                    f"Joplin did not return an id for tag {title!r}", code="INVALID_API_RESPONSE"
                )
            target.append(tag_id)
        current = [str(tag["id"]) for tag in attached]
        for tag_id in dict.fromkeys(target):
            if tag_id not in current:
                client.add_tag_to_note(tag_id, note_id)
        if requested is None:
            matches = (JoplinMcpService._matching_tag(attached, title) for title in remove)
            dropped = {str(tag["id"]) for tag in matches if tag is not None} - set(target)
        else:
            dropped = set(current) - set(target)
        for tag_id in current:
            if tag_id in dropped:
                client.remove_tag_from_note(tag_id, note_id)

    @classmethod
    def _matching_tag(cls, tags: list[dict[str, Any]], title: str) -> dict[str, Any] | None:
        exact = (
            tag for tag in tags if unicodedata.normalize("NFC", str(tag.get("title"))) == title
        )
        similar = (tag for tag in tags if cls._name_key(tag.get("title")) == cls._name_key(title))
        return next(exact, None) or next(similar, None)

    @classmethod
    def _titled(cls, items: list[dict[str, Any]], pattern: object) -> list[dict[str, Any]]:
        """Filter by title here: Joplin folds only ASCII case and treats _ and % as wildcards."""
        parts = cls._name_key(cls._nonempty_text(pattern, name="title")).split("*")
        expression = re.compile(".*".join(re.escape(part) for part in parts), re.DOTALL)
        return [item for item in items if expression.fullmatch(cls._name_key(item.get("title")))]

    def list_notebooks(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(
            arguments, {"limit", "page", "title", "include_deleted", "include_note_counts"}
        )
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        include_deleted = self._boolean(arguments.get("include_deleted"), name="include_deleted")
        counts = self._boolean(arguments.get("include_note_counts"), name="include_note_counts")
        fields = JoplinClient.FOLDER_METADATA_FIELDS
        client = self._client_when_available()
        if "title" in arguments:
            matches = self._titled(
                client.list_folders(include_deleted=include_deleted), arguments["title"]
            )
            result = self._slice("notebooks", matches, limit=limit, page=page)
        else:
            params = {"include_deleted": 1} if include_deleted else None
            notebooks, has_more = client.get_page(
                "/folders", fields=fields, limit=limit, page=page, params=params
            )
            result = self._listing(
                "notebooks", notebooks, limit=limit, page=page, has_more=has_more
            )
        if counts:
            totals = Counter(
                note.get("parent_id") for note in client.list_notes(fields="parent_id")
            )
            for notebook in result["notebooks"]:
                notebook["note_count"] = totals[notebook.get("id")]
        return result

    def get_notebook(self, notebook_id_value: object) -> dict[str, Any]:
        notebook_id = self._notebook_id(notebook_id_value)
        client = self._client_when_available()
        return {"notebook": self._require_notebook(client, notebook_id)}

    def create_notebook(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - _NOTEBOOK_EDITABLE_FIELDS
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        title = self._nonempty_text(arguments.get("title"), name="title")
        parent_id_value = arguments.get("parent_id", "")
        if not isinstance(parent_id_value, str):
            raise ToolServiceError("parent_id must be a string", code="INVALID_ARGUMENT")
        parent_id = parent_id_value.strip()
        fields: dict[str, Any] = {}
        if "icon" in arguments:
            fields["icon"] = self._folder_icon(arguments["icon"])
        for name in ("user_created_time", "user_updated_time"):
            if name in arguments:
                value = arguments[name]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ToolServiceError(
                        f"{name} must be a non-negative integer", code="INVALID_ARGUMENT"
                    )
                fields[name] = value
        with self._create_lock:
            client = self._client_when_available()
            if parent_id:
                parent = self._require_notebook(client, parent_id)
                if parent.get("deleted_time"):
                    raise ToolServiceError(
                        f"notebook is in trash: {parent_id}",
                        code="NOTEBOOK_NOT_ACTIVE",
                        details={"notebook_id": parent_id},
                    )
            matching = self._named_notebooks(client, title=title, parent_id=parent_id)
            if matching:
                self._raise_already_exists(
                    "notebook",
                    matching,
                    identity={"parent_id": parent_id, "title": title},
                    update_tool="joplin_update_notebook",
                )
            created = client.create_folder(title=title, parent_id=parent_id)
            notebook_id = str(created.get("id") or "")
            if not notebook_id:
                raise ToolServiceError(
                    "Joplin did not return an id for the new notebook",
                    code="INVALID_API_RESPONSE",
                )
            if fields:
                client.update_folder(notebook_id, fields)
            return {"notebook": self._require_notebook(client, notebook_id)}

    def update_notebook(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - _NOTEBOOK_EDITABLE_FIELDS - {"notebook_id"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        notebook_id = self._notebook_id(arguments.get("notebook_id"))
        fields: dict[str, Any] = {}
        for name in ("title", "parent_id"):
            if name in arguments:
                value = arguments[name]
                if not isinstance(value, str):
                    raise ToolServiceError(f"{name} must be a string", code="INVALID_ARGUMENT")
                if name == "title" and not value.strip():
                    raise ToolServiceError(
                        "title must be a non-empty string", code="INVALID_ARGUMENT"
                    )
                fields[name] = value.strip() if name in {"title", "parent_id"} else value
        if "icon" in arguments:
            fields["icon"] = self._folder_icon(arguments["icon"])
        for name in ("user_created_time", "user_updated_time"):
            if name in arguments:
                value = arguments[name]
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ToolServiceError(
                        f"{name} must be a non-negative integer", code="INVALID_ARGUMENT"
                    )
                fields[name] = value
        if not fields:
            raise ToolServiceError(
                "at least one notebook field must be provided", code="INVALID_ARGUMENT"
            )
        client = self._client_when_available()
        self._require_notebook(client, notebook_id)
        parent_id = fields.get("parent_id")
        if isinstance(parent_id, str) and parent_id:
            if parent_id == notebook_id:
                raise ToolServiceError(
                    "a notebook cannot be its own parent", code="INVALID_ARGUMENT"
                )
            self._require_notebook(client, parent_id)
        client.update_folder(notebook_id, fields)
        return {"notebook": self._require_notebook(client, notebook_id)}

    def delete_notebook(self, notebook_id_value: object) -> dict[str, Any]:
        notebook_id = self._notebook_id(notebook_id_value)
        client = self._client_when_available()
        notebook = self._require_notebook(client, notebook_id)
        if notebook.get("deleted_time"):
            return {"notebook_id": notebook_id, "trashed": True, "already_trashed": True}
        client.delete_folder(notebook_id)
        return {"notebook_id": notebook_id, "trashed": True, "already_trashed": False}

    def restore_notebook(self, notebook_id_value: object) -> dict[str, Any]:
        notebook_id = self._notebook_id(notebook_id_value)
        client = self._client_when_available()
        notebook = self._require_notebook(client, notebook_id)
        if not notebook.get("deleted_time"):
            return {"notebook": notebook, "restored": True, "already_active": True}
        client.restore_folder(notebook_id)
        return {
            "notebook": self._require_notebook(client, notebook_id),
            "restored": True,
            "already_active": False,
        }

    def _note_page(
        self, client: JoplinClient, path: str, arguments: Mapping[str, object]
    ) -> dict[str, Any]:
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        order_by, order_dir = self._note_order(arguments)
        params = {
            name: 1
            for name in ("include_deleted", "include_conflicts")
            if self._boolean(arguments.get(name), name=name)
        }
        notes, has_more = client.get_page(
            path,
            fields=f"{JoplinClient.NOTE_SUMMARY_FIELDS},created_time",
            limit=limit,
            page=page,
            params=params,
            order_by=order_by,
            order_dir=order_dir,
        )
        return self._listing("notes", notes, limit=limit, page=page, has_more=has_more)

    def list_notebook_notes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"notebook_id", *_NOTE_LIST_ARGUMENTS})
        notebook_id = self._notebook_id(arguments.get("notebook_id"))
        client = self._client_when_available()
        self._require_notebook(client, notebook_id)
        return {
            "notebook_id": notebook_id,
            **self._note_page(client, f"/folders/{notebook_id}/notes", arguments),
        }

    def list_notes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, set(_NOTE_LIST_ARGUMENTS))
        return self._note_page(self._client_when_available(), "/notes", arguments)

    def get_note(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"note_id", "outline", "section", "offset", "max_chars"})
        note_id = self._note_id(arguments.get("note_id"))
        outline = self._boolean(arguments.get("outline"), name="outline")
        offset, max_chars = self._window_arguments(arguments)
        section_name = arguments.get("section")
        if section_name is not None:
            section_name = self._nonempty_text(section_name, name="section")
        windowed = bool(offset) or max_chars is not None
        if outline and (section_name is not None or windowed):
            raise ToolServiceError(
                "outline cannot be combined with section, offset, or max_chars",
                code="INVALID_ARGUMENT",
            )
        client = self._client_when_available()
        note = self._enrich_note(client, self._require_note(client, note_id, need_body=True))
        body = note["body"]
        if outline:
            note.pop("body")
            note["outline"] = note_outline(body)
            note["body_chars"] = len(body)
            return {"note": note}
        if section_name is not None:
            try:
                section = resolve_section(body, section_name)
            except NoteTextError as exc:
                raise ToolServiceError(
                    str(exc), code=exc.code, details={"note_id": note_id}
                ) from None
            body = body[section.start : section.end]
            note["section"] = {"path": section.path, "heading": section.heading}
        if section_name is not None or windowed:
            window = self._text_window(body, offset=offset, max_chars=max_chars)
            note["body"] = window.pop("text")
            note["body_range"] = window
        return {"note": note}

    def get_notes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"note_ids", "max_chars"})
        raw_ids = arguments.get("note_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ToolServiceError("note_ids must be a non-empty array", code="INVALID_ARGUMENT")
        note_ids = list(dict.fromkeys(self._item_id(item, name="note_ids[]") for item in raw_ids))
        if len(note_ids) > _MAX_BATCH_NOTES:
            raise ToolServiceError(
                f"at most {_MAX_BATCH_NOTES} notes can be read in one call",
                code="INVALID_ARGUMENT",
            )
        budget = self._integer(
            arguments.get("max_chars"), name="max_chars", default=DEFAULT_BATCH_CHARS, minimum=1
        )
        client = self._client_when_available()
        notes: list[dict[str, Any]] = []
        missing: list[str] = []
        locked: list[str] = []
        titles: dict[str, str | None] = {"": None}
        for note_id in note_ids:
            try:
                raw = client.get_note(
                    note_id,
                    include_deleted=True,
                    fields=f"{JoplinClient.NOTE_SUMMARY_FIELDS},body,created_time,is_todo,"
                    "todo_due,todo_completed",
                )
            except NoteLockedError:
                locked.append(note_id)
                continue
            if raw is None:
                missing.append(note_id)
                continue
            parent_id = str(raw.get("parent_id") or "")
            if parent_id not in titles:
                folder = client.get_folder(parent_id)
                titles[parent_id] = str(folder.get("title") or "") if folder else None
            raw["body"] = str(raw.get("body") or "")
            raw["notebook_title"] = titles[parent_id]
            raw["tags"] = sorted(
                str(tag["title"]) for tag in client.list_note_tags(note_id) if tag.get("title")
            )
            notes.append(raw)
        # Short notes take only what they need; the rest goes to the longer ones.
        by_length = sorted(notes, key=lambda note: len(note["body"]))
        for index, note in enumerate(by_length):
            share = budget // (len(by_length) - index)
            window = self._text_window(note["body"], offset=0, max_chars=share)
            note["body"] = window.pop("text")
            note["body_range"] = window
            budget -= window["returned_chars"]
        return {"notes": notes, "count": len(notes), "not_found": missing, "locked": locked}

    def create_note(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - _EDITABLE_FIELDS - {"tags", "notebook_title", "attachments"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        editable_arguments = {
            key: value
            for key, value in arguments.items()
            if key not in {"notebook_title", "attachments"}
        }
        fields = self._editable_fields(editable_arguments)
        title = fields.pop("title", None)
        if not isinstance(title, str) or not title.strip():
            raise ToolServiceError("title must be a non-empty string", code="INVALID_ARGUMENT")
        title = title.strip()
        has_body = "body" in fields
        body = fields.pop("body", None)
        if has_body and "body_html" in fields:
            raise ToolServiceError(
                "body and body_html are mutually exclusive", code="INVALID_ARGUMENT"
            )
        if body is None and "body_html" not in fields:
            body = ""
        parent_id = str(fields.pop("parent_id", "")).strip()
        tags = self._tags(arguments.get("tags"))
        attachments = self._attachment_specs(arguments.get("attachments"))
        notebook_title = arguments.get("notebook_title")
        if notebook_title is not None and (
            not isinstance(notebook_title, str) or not notebook_title.strip()
        ):
            raise ToolServiceError(
                "notebook_title must be a non-empty string", code="INVALID_ARGUMENT"
            )
        if parent_id and notebook_title is not None:
            raise ToolServiceError(
                "parent_id and notebook_title are mutually exclusive", code="INVALID_ARGUMENT"
            )
        with self._create_lock:
            client = self._client_when_available()
            if parent_id:
                parent = self._require_notebook(client, parent_id)
                if parent.get("deleted_time"):
                    raise ToolServiceError(
                        f"notebook is in trash: {parent_id}",
                        code="NOTEBOOK_NOT_ACTIVE",
                        details={"notebook_id": parent_id},
                    )
            else:
                requested_title = (
                    notebook_title.strip() if isinstance(notebook_title, str) else "MCP Notes"
                )
                matching_notebooks = self._named_notebooks(
                    client, title=requested_title, parent_id=""
                )
                if len(matching_notebooks) > 1:
                    raise ToolServiceError(
                        "multiple root notebooks match notebook_title; pass an exact parent_id",
                        code="NOTEBOOK_PATH_AMBIGUOUS",
                        details={
                            "title": requested_title,
                            "existing_ids": sorted(
                                str(folder.get("id") or "")
                                for folder in matching_notebooks
                                if folder.get("id")
                            ),
                        },
                    )
                if matching_notebooks:
                    folder = matching_notebooks[0]
                    if folder.get("deleted_time"):
                        notebook_id = str(folder.get("id") or "")
                        raise ToolServiceError(
                            f"matching notebook is in trash: {notebook_id}",
                            code="NOTEBOOK_NOT_ACTIVE",
                            details={"notebook_id": notebook_id, "title": requested_title},
                        )
                else:
                    folder = client.create_folder(title=requested_title)
                parent_id = str(folder.get("id") or "")
                if not parent_id:
                    raise ToolServiceError(
                        "Joplin did not return an id for the note notebook",
                        code="INVALID_API_RESPONSE",
                    )
            matching_notes = self._named_notes(client, title=title, parent_id=parent_id)
            if matching_notes:
                self._raise_already_exists(
                    "note",
                    matching_notes,
                    identity={"parent_id": parent_id, "title": title},
                    update_tool="joplin_update_note",
                )
            created = client.create_note(
                title=title, body=body, parent_id=parent_id, extra_fields=fields
            )
            note_id = str(created.get("id") or "")
            if not note_id:
                raise ToolServiceError(
                    "Joplin did not return an id for the new note", code="INVALID_API_RESPONSE"
                )
        if tags:
            self._set_tags(client, note_id, tags)
        attached_resources: list[dict[str, Any]] = []
        if attachments:
            try:
                links: list[str] = []
                for attachment in attachments:
                    uploaded = client.create_resource(
                        attachment["data"],
                        filename=attachment["filename"],
                        mime=attachment["mime"],
                        title=attachment["title"],
                    )
                    resource_id = str(uploaded.get("id") or "")
                    if not resource_id:
                        raise ToolServiceError(
                            "Joplin did not return an id for an uploaded attachment",
                            code="INVALID_API_RESPONSE",
                        )
                    resource = self._require_resource(client, resource_id)
                    attached_resources.append(resource)
                    label = str(attachment["alt_text"])
                    label = label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
                    prefix = "!" if str(attachment["mime"]).casefold().startswith("image/") else ""
                    links.append(f"{prefix}[{label}](:/{resource_id})")
                current = self._require_note(client, note_id)
                current_body = str(current.get("body") or "")
                separator = "\n\n" if current_body else ""
                client.update_note(note_id, {"body": current_body + separator + "\n\n".join(links)})
            except (ApiError, ToolServiceError) as exc:
                raise ToolServiceError(
                    f"note was created but attachment processing did not complete: {exc}",
                    code="PARTIAL_NOTE_CREATE",
                    details={
                        "note_id": note_id,
                        "created_resource_ids": [
                            str(resource.get("id") or "") for resource in attached_resources
                        ],
                    },
                ) from None
        result: dict[str, Any] = {
            "note": self._enrich_note(client, self._require_note(client, note_id))
        }
        if attached_resources:
            result["created_resources"] = attached_resources
        return result

    def list_note_changes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"cursor", "since"})
        since = self._integer(arguments.get("since"), name="since", default=0, minimum=0)
        cursor = arguments.get("cursor", "0")
        if not isinstance(cursor, str) or not (cursor.isascii() and cursor.isdigit()):
            raise ToolServiceError(
                "cursor must be a value returned by this tool", code="INVALID_ARGUMENT"
            )
        client = self._client_when_available()
        while True:
            feed = client.get_events(cursor)
            events = [
                item
                for item in feed.get("items") or []
                if item.get("item_type") == 1 and int(item.get("created_time") or 0) >= since
            ]
            following = str(feed.get("cursor") or cursor)
            has_more = bool(feed.get("has_more")) and following != cursor
            cursor = following
            if events or not has_more:
                break
        changes = []
        for event in events:
            note_id = str(event.get("item_id") or "")
            change = {
                "note_id": note_id,
                "change": _CHANGE_TYPES.get(int(event.get("type") or 0), "updated"),
                "time": event.get("created_time"),
            }
            # The feed reports a move to trash as an update, so check the note itself.
            note = client.get_note(
                note_id, include_deleted=True, fields="id,title,parent_id,deleted_time"
            )
            if note is None:
                change["change"] = "deleted"
            else:
                change.update(title=note.get("title"), parent_id=note.get("parent_id"))
                if note.get("deleted_time"):
                    change["change"] = "trashed"
            changes.append(change)
        return {
            "changes": changes,
            "count": len(changes),
            "cursor": cursor,
            "has_more": has_more,
        }

    @staticmethod
    def _note_revisions(client: JoplinClient, note_id: str) -> list[dict[str, Any]]:
        return [
            {"id": item.get("id"), "saved_time": item.get("item_updated_time")}
            for item in client.list_revisions(fields="id,item_type,item_id,item_updated_time")
            if item.get("item_id") == note_id and item.get("item_type") == 1
        ]

    def list_note_revisions(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"note_id", "limit", "page"})
        note_id = self._note_id(arguments.get("note_id"))
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        client = self._client_when_available()
        # Joplin cannot filter revisions by note. A permanently deleted note
        # keeps its history, so the note itself is not required to exist.
        revisions = self._note_revisions(client, note_id)
        revisions.sort(key=lambda item: item["saved_time"] or 0, reverse=True)
        return {
            "note_id": note_id,
            **self._slice("revisions", revisions, limit=limit, page=page),
        }

    def delete_note_history(self, note_id_value: object) -> dict[str, Any]:
        note_id = self._note_id(note_id_value)
        client = self._client_when_available()
        count = len(self._note_revisions(client, note_id))
        if not count:
            # Deleted notes keep their history, so only an unknown ID is an error.
            self._require_note(client, note_id)
        if not client.can_delete_note_history():
            raise ToolServiceError(
                "this Joplin version cannot delete note history; Joplin 3.6 or newer is required",
                code="JOPLIN_VERSION_UNSUPPORTED",
            )
        client.delete_note_history(note_id)
        return {
            "note_id": note_id,
            "deleted": True,
            "permanent": True,
            "deleted_revisions": count,
        }

    def get_note_revision(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"revision_id", "offset", "max_chars"})
        revision_id = self._item_id(arguments.get("revision_id"), name="revision_id")
        offset, max_chars = self._window_arguments(arguments)
        client = self._client_when_available()
        revision = client.get_revision(revision_id, fields=REVISION_FIELDS)
        if revision is None or revision.get("item_type") != 1:
            raise ToolServiceError(
                f"note revision not found: {revision_id}",
                code="REVISION_NOT_FOUND",
                details={"revision_id": revision_id},
            )
        content = rebuild_revision(
            revision, lambda parent: client.get_revision(parent, fields=REVISION_FIELDS)
        )
        window = self._text_window(content["body"], offset=offset, max_chars=max_chars)
        return {
            "revision": {
                "id": revision_id,
                "note_id": revision.get("item_id"),
                "saved_time": revision.get("item_updated_time"),
                "title": content["title"],
                "body": window.pop("text"),
                "body_range": window,
                "metadata": content["metadata"],
            }
        }

    def _body_edit(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        """Validate append, prepend, and replace_text into edit_body arguments."""
        edit: dict[str, Any] = {}
        for name in ("append", "prepend"):
            if name in arguments:
                value = arguments[name]
                if not isinstance(value, str) or not value:
                    raise ToolServiceError(
                        f"{name} must be a non-empty string", code="INVALID_ARGUMENT"
                    )
                edit[name] = value
        if "replace_text" in arguments:
            operation = arguments["replace_text"]
            if not isinstance(operation, dict) or set(operation) != {"find", "replace"}:
                raise ToolServiceError(
                    "replace_text must contain exactly find and replace", code="INVALID_ARGUMENT"
                )
            if not all(isinstance(value, str) for value in operation.values()):
                raise ToolServiceError(
                    "replace_text.find and replace must be strings", code="INVALID_ARGUMENT"
                )
            if not operation["find"]:
                raise ToolServiceError(
                    "replace_text.find must be a non-empty string", code="INVALID_ARGUMENT"
                )
            edit.update(operation)
        return edit

    def update_note(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        note_id = self._note_id(arguments.get("note_id"))
        fields = self._editable_fields(
            {key: value for key, value in arguments.items() if key not in _NOTE_EDIT_ARGUMENTS}
        )
        if "body" in fields and "body_html" in fields:
            raise ToolServiceError(
                "body and body_html are mutually exclusive", code="INVALID_ARGUMENT"
            )
        edit = self._body_edit(arguments)
        if edit and ("body" in fields or "body_html" in fields):
            raise ToolServiceError(
                "append, prepend, and replace_text cannot be combined with body or body_html",
                code="INVALID_ARGUMENT",
            )
        tags = self._tags(arguments.get("tags")) if "tags" in arguments else None
        add_tags = self._tags(arguments.get("add_tags"))
        remove_tags = self._tags(arguments.get("remove_tags"))
        if tags is not None and (add_tags or remove_tags):
            raise ToolServiceError(
                "tags replaces the whole set and cannot be combined with add_tags or remove_tags",
                code="INVALID_ARGUMENT",
            )
        if set(add_tags) & set(remove_tags):
            raise ToolServiceError(
                "the same tag cannot be in add_tags and remove_tags", code="INVALID_ARGUMENT"
            )
        has_tags = tags is not None or bool(add_tags or remove_tags)
        if not fields and not edit and not has_tags:
            raise ToolServiceError(
                "at least one note field or tags must be provided", code="INVALID_ARGUMENT"
            )
        client = self._client_when_available()
        # Partial edits read the body and write it back, so body writes must not interleave.
        writes_body = bool(edit) or "body" in fields or "body_html" in fields
        with self._body_lock if writes_body else contextlib.nullcontext():
            note = self._require_note(client, note_id, need_body=bool(edit))
            if edit:
                try:
                    fields["body"] = edit_body(str(note.get("body") or ""), **edit)
                except NoteTextError as exc:
                    raise ToolServiceError(
                        str(exc), code=exc.code, details={"note_id": note_id}
                    ) from None
            if fields:
                client.update_note(note_id, fields)
        if has_tags:
            self._set_tags(client, note_id, tags, add=add_tags, remove=remove_tags)
        return {"note": self._enrich_note(client, self._require_note(client, note_id))}

    def delete_note(self, note_id_value: object) -> dict[str, Any]:
        note_id = self._note_id(note_id_value)
        client = self._client_when_available()
        note = self._require_note(client, note_id)
        if note.get("deleted_time"):
            return {"note_id": note_id, "trashed": True, "already_trashed": True}
        client.delete_note(note_id)
        return {"note_id": note_id, "trashed": True, "already_trashed": False}

    def restore_note(self, note_id_value: object) -> dict[str, Any]:
        note_id = self._note_id(note_id_value)
        client = self._client_when_available()
        note = self._require_note(client, note_id)
        if not note.get("deleted_time"):
            return {
                "note": self._enrich_note(client, note),
                "restored": True,
                "already_active": True,
            }
        client.restore_note(note_id)
        return {
            "note": self._enrich_note(client, self._require_note(client, note_id)),
            "restored": True,
            "already_active": False,
        }

    def search_notes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"query", "limit", "page"})
        query = self._nonempty_text(arguments.get("query"), name="query")
        limit = self._limit(arguments.get("limit"), default=50)
        page = self._page(arguments.get("page"))
        client = self._client_when_available()
        notes, has_more = client.get_page(
            "/search",
            fields=f"{JoplinClient.NOTE_SUMMARY_FIELDS},body",
            limit=limit,
            page=page,
            params={"query": query},
            order_by=None,
        )
        for note in notes:
            note.update(search_excerpt(str(note.pop("body", None) or ""), query))
        return {
            "query": query,
            **self._listing("notes", notes, limit=limit, page=page, has_more=has_more),
        }

    def list_tags(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"limit", "page", "title"})
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        fields = JoplinClient.TAG_METADATA_FIELDS
        client = self._client_when_available()
        if "title" in arguments:
            matches = self._titled(client.list_tags(), arguments["title"])
            return self._slice("tags", matches, limit=limit, page=page)
        tags, has_more = client.get_page("/tags", fields=fields, limit=limit, page=page)
        return self._listing("tags", tags, limit=limit, page=page, has_more=has_more)

    def get_tag(self, tag_id_value: object) -> dict[str, Any]:
        tag_id = self._tag_id(tag_id_value)
        client = self._client_when_available()
        return {"tag": self._require_tag(client, tag_id)}

    def create_tag(self, title_value: object) -> dict[str, Any]:
        title = self._nonempty_text(title_value, name="title")
        with self._create_lock:
            client = self._client_when_available()
            matching = [
                tag
                for tag in client.list_tags()
                if self._name_key(tag.get("title")) == self._name_key(title)
            ]
            if matching:
                self._raise_already_exists(
                    "tag",
                    matching,
                    identity={"title": title},
                    update_tool="joplin_update_tag",
                )
            created = client.create_tag(title)
            tag_id = str(created.get("id") or "")
            if not tag_id:
                raise ToolServiceError(
                    "Joplin did not return an id for the new tag", code="INVALID_API_RESPONSE"
                )
            return {"tag": self._require_tag(client, tag_id), "created": True}

    def update_tag(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - {"tag_id", "title"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        tag_id = self._tag_id(arguments.get("tag_id"))
        title = self._nonempty_text(arguments.get("title"), name="title")
        client = self._client_when_available()
        self._require_tag(client, tag_id)
        client.update_tag(tag_id, {"title": title})
        return {"tag": self._require_tag(client, tag_id)}

    def delete_tag(self, tag_id_value: object) -> dict[str, Any]:
        tag_id = self._tag_id(tag_id_value)
        client = self._client_when_available()
        self._require_tag(client, tag_id)
        client.delete_tag(tag_id)
        return {"tag_id": tag_id, "deleted": True, "permanent": True}

    def list_tag_notes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"tag_id", "limit", "page"})
        tag_id = self._tag_id(arguments.get("tag_id"))
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        client = self._client_when_available()
        self._require_tag(client, tag_id)
        notes, has_more = client.get_page(
            f"/tags/{tag_id}/notes",
            fields="id,parent_id,title,updated_time",
            limit=limit,
            page=page,
        )
        return {
            "tag_id": tag_id,
            **self._listing("notes", notes, limit=limit, page=page, has_more=has_more),
        }

    def add_tag_to_note(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - {"tag_id", "note_id"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        tag_id = self._tag_id(arguments.get("tag_id"))
        note_id = self._note_id(arguments.get("note_id"))
        client = self._client_when_available()
        self._require_tag(client, tag_id)
        self._require_note(client, note_id)
        current_ids = {str(tag.get("id") or "") for tag in client.list_note_tags(note_id)}
        already_attached = tag_id in current_ids
        if not already_attached:
            client.add_tag_to_note(tag_id, note_id)
        return {
            "note": self._enrich_note(client, self._require_note(client, note_id)),
            "tag_id": tag_id,
            "attached": True,
            "already_attached": already_attached,
        }

    def remove_tag_from_note(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - {"tag_id", "note_id"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        tag_id = self._tag_id(arguments.get("tag_id"))
        note_id = self._note_id(arguments.get("note_id"))
        client = self._client_when_available()
        self._require_tag(client, tag_id)
        self._require_note(client, note_id)
        current_ids = {str(tag.get("id") or "") for tag in client.list_note_tags(note_id)}
        was_attached = tag_id in current_ids
        if was_attached:
            client.remove_tag_from_note(tag_id, note_id)
        return {
            "note": self._enrich_note(client, self._require_note(client, note_id)),
            "tag_id": tag_id,
            "removed": True,
            "was_attached": was_attached,
        }

    def list_resources(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"limit", "page"})
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        client = self._client_when_available()
        resources, has_more = client.get_page(
            "/resources", fields=JoplinClient.RESOURCE_METADATA_FIELDS, limit=limit, page=page
        )
        return self._listing("resources", resources, limit=limit, page=page, has_more=has_more)

    def get_resource(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"resource_id", "include_ocr_text", "offset", "max_chars"})
        resource_id = self._resource_id(arguments.get("resource_id"))
        include_ocr = self._boolean(arguments.get("include_ocr_text"), name="include_ocr_text")
        offset, max_chars = self._window_arguments(arguments)
        if not include_ocr and (offset or max_chars is not None):
            raise ToolServiceError(
                "offset and max_chars require include_ocr_text", code="INVALID_ARGUMENT"
            )
        client = self._client_when_available()
        result = {"resource": self._require_resource(client, resource_id)}
        if include_ocr:
            stored = client.get_resource(resource_id, fields="id,ocr_text") or {}
            result["ocr"] = self._text_window(
                str(stored.get("ocr_text") or ""), offset=offset, max_chars=max_chars
            )
        return result

    def read_image(self, resource_id_value: object) -> dict[str, Any]:
        resource_id = self._resource_id(resource_id_value)
        client = self._client_when_available()
        resource = self._require_resource(client, resource_id)
        size = resource.get("size")
        data = b""
        if not isinstance(size, int) or size <= _MAX_IMAGE_BYTES:
            data = client.get_resource_file(resource_id)
            size = len(data)
        if size > _MAX_IMAGE_BYTES:
            raise ToolServiceError(
                f"image exceeds {_MAX_IMAGE_BYTES} bytes",
                code="RESOURCE_TOO_LARGE",
                details={"max_bytes": _MAX_IMAGE_BYTES, "actual_bytes": size},
            )
        mime = _image_mime(data)
        if mime is None:
            raise ToolServiceError(
                "resource is not a PNG, JPEG, GIF, or WebP image",
                code="UNSUPPORTED_IMAGE",
                details={"resource_id": resource_id, "mime": resource.get("mime")},
            )
        image = {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": mime}
        return ToolPayload({"resource": resource}, content=(image,))

    def read_resource(self, resource_id_value: object) -> dict[str, Any]:
        resource_id = self._resource_id(resource_id_value)
        client = self._client_when_available()
        resource = self._require_resource(client, resource_id)
        data = client.get_resource_file(resource_id)
        if len(data) > _MAX_RESOURCE_BYTES:
            raise ToolServiceError(
                f"resource exceeds {_MAX_RESOURCE_BYTES} bytes",
                code="RESOURCE_TOO_LARGE",
                details={"max_bytes": _MAX_RESOURCE_BYTES, "actual_bytes": len(data)},
            )
        return {
            "resource": resource,
            "content_base64": base64.b64encode(data).decode("ascii"),
        }

    def create_resource(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - {"filename", "mime", "title", "content_base64"}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        filename = self._nonempty_text(arguments.get("filename"), name="filename")
        mime = self._nonempty_text(arguments.get("mime"), name="mime")
        title_value = arguments.get("title")
        if title_value is not None and not isinstance(title_value, str):
            raise ToolServiceError("title must be a string", code="INVALID_ARGUMENT")
        data = self._resource_data(arguments.get("content_base64"))
        title = title_value if isinstance(title_value, str) else filename
        with self._create_lock:
            client = self._client_when_available()
            matching = [
                resource
                for resource in client.list_resources()
                if self._name_key(resource.get("title")) == self._name_key(title)
            ]
            if matching:
                self._raise_already_exists(
                    "resource",
                    matching,
                    identity={"title": title},
                    update_tool="joplin_update_resource",
                )
            created = client.create_resource(
                data,
                filename=filename,
                mime=mime,
                title=title_value if isinstance(title_value, str) else None,
            )
            resource_id = str(created.get("id") or "")
            if not resource_id:
                raise ToolServiceError(
                    "Joplin did not return an id for the new resource",
                    code="INVALID_API_RESPONSE",
                )
            return {"resource": self._require_resource(client, resource_id)}

    def update_resource(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        unknown = set(arguments) - {
            "resource_id",
            "filename",
            "mime",
            "title",
            "content_base64",
        }
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        resource_id = self._resource_id(arguments.get("resource_id"))
        has_content = "content_base64" in arguments
        fields: dict[str, Any] = {}
        for name in ("title", "filename", "mime"):
            if name in arguments:
                value = arguments[name]
                if not isinstance(value, str) or not value.strip():
                    raise ToolServiceError(
                        f"{name} must be a non-empty string", code="INVALID_ARGUMENT"
                    )
                fields[name] = value.strip()
        if not fields and not has_content:
            raise ToolServiceError(
                "at least one resource field or content_base64 must be provided",
                code="INVALID_ARGUMENT",
            )
        client = self._client_when_available()
        current = self._require_resource(client, resource_id)
        data = self._resource_data(arguments.get("content_base64")) if has_content else None
        filename = str(
            fields.get("filename") or current.get("filename") or current.get("title") or resource_id
        )
        mime = str(fields.get("mime") or current.get("mime") or "application/octet-stream")
        client.update_resource(
            resource_id,
            fields,
            data=data,
            filename=filename if data is not None else None,
            mime=mime if data is not None else None,
        )
        return {"resource": self._require_resource(client, resource_id)}

    def delete_resource(self, resource_id_value: object) -> dict[str, Any]:
        resource_id = self._resource_id(resource_id_value)
        client = self._client_when_available()
        self._require_resource(client, resource_id)
        client.delete_resource(resource_id)
        return {"resource_id": resource_id, "deleted": True, "permanent": True}

    def list_note_resources(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"note_id", "limit", "page"})
        note_id = self._note_id(arguments.get("note_id"))
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        client = self._client_when_available()
        self._require_note(client, note_id)
        resources, has_more = client.get_page(
            f"/notes/{note_id}/resources",
            fields=JoplinClient.RESOURCE_METADATA_FIELDS,
            limit=limit,
            page=page,
        )
        return {
            "note_id": note_id,
            **self._listing("resources", resources, limit=limit, page=page, has_more=has_more),
        }

    def list_resource_notes(self, arguments: Mapping[str, object]) -> dict[str, Any]:
        self._reject_unknown(arguments, {"resource_id", "limit", "page"})
        resource_id = self._resource_id(arguments.get("resource_id"))
        limit, page = self._limit(arguments.get("limit")), self._page(arguments.get("page"))
        client = self._client_when_available()
        self._require_resource(client, resource_id)
        notes = client.list_resource_notes(resource_id, max_results=page * limit + 1)
        return {
            "resource_id": resource_id,
            **self._slice("notes", notes, limit=limit, page=page),
        }
