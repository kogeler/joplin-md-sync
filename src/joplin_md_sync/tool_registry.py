"""Shared Joplin tool definitions for every agent interface."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from joplin_md_sync.mcp_service import DEFAULT_BATCH_CHARS, JoplinMcpService, ToolServiceError
from joplin_md_sync.tool_schema import mutable_json, validate_schema_definition

JsonObject = dict[str, Any]
ToolHandler = Callable[[Mapping[str, object]], JsonObject]
ToolEffect = Literal["read", "write", "destructive", "unknown"]


def _freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    title: str
    description: str
    input_schema: Mapping[str, object]
    annotations: Mapping[str, object]
    handler: ToolHandler
    output_schema: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "input_schema", _freeze(self.input_schema))
        object.__setattr__(self, "annotations", _freeze(self.annotations))
        if self.output_schema is not None:
            object.__setattr__(self, "output_schema", _freeze(self.output_schema))

    def to_mcp_json(self) -> JsonObject:
        result: JsonObject = {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": mutable_json(self.input_schema),
            "annotations": mutable_json(self.annotations),
        }
        if self.output_schema is not None:
            result["outputSchema"] = mutable_json(self.output_schema)
        return result


def tool_effect(tool: ToolDefinition) -> ToolEffect:
    read_only = tool.annotations.get("readOnlyHint")
    destructive = tool.annotations.get("destructiveHint")
    if read_only is True and destructive is True:
        raise ValueError(f"tool {tool.name} is both read-only and destructive")
    if read_only is True:
        return "read"
    if destructive is True:
        return "destructive"
    if read_only is False:
        return "write"
    return "unknown"


class ToolRegistry:
    """Immutable ordered registry and exact-name lookup."""

    def __init__(self, definitions: tuple[ToolDefinition, ...]) -> None:
        if not definitions:
            raise ValueError("tool registry must not be empty")
        by_name: dict[str, ToolDefinition] = {}
        for tool in definitions:
            if not tool.name or tool.name in by_name:
                raise ValueError(f"duplicate or empty tool name: {tool.name!r}")
            if tool_effect(tool) == "unknown":
                raise ValueError(f"tool {tool.name} has unknown effect annotations")
            validate_schema_definition(tool.input_schema, path=f"tool {tool.name}")
            by_name[tool.name] = tool
        self._definitions = definitions
        self._by_name = MappingProxyType(by_name)

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        return self._definitions

    def get(self, name: str) -> ToolDefinition | None:
        return self._by_name.get(name)

    def __iter__(self) -> Iterator[ToolDefinition]:
        return iter(self._definitions)

    def __len__(self) -> int:
        return len(self._definitions)


def _object_schema(properties: JsonObject, *, required: tuple[str, ...] = ()) -> JsonObject:
    schema: JsonObject = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


_NOTE_ID = {"type": "string", "minLength": 1, "description": "Joplin note ID."}
_NOTEBOOK_ID = {"type": "string", "minLength": 1, "description": "Joplin notebook ID."}
_TAG_ID = {"type": "string", "minLength": 1, "description": "Joplin tag ID."}
_RESOURCE_ID = {"type": "string", "minLength": 1, "description": "Joplin resource ID."}
_LIMIT = {"type": "integer", "minimum": 1, "maximum": 100, "default": 100}
_PAGE = {
    "type": "integer",
    "minimum": 1,
    "default": 1,
    "description": "Result page; request the next one while has_more is true.",
}
_PAGING = {"limit": _LIMIT, "page": _PAGE}
_NOTE_LISTING: JsonObject = {
    **_PAGING,
    "order_by": {
        "type": "string",
        "enum": ["id", "title", "created_time", "updated_time"],
        "default": "id",
        "description": "Use updated_time with order_dir desc for recently changed notes.",
    },
    "order_dir": {"type": "string", "enum": ["asc", "desc"], "default": "asc"},
    "include_deleted": {"type": "boolean", "default": False},
    "include_conflicts": {"type": "boolean", "default": False},
}
_TITLE_FILTER = {
    "type": "string",
    "minLength": 1,
    "description": "Return only this title, ignoring case; * is a wildcard, e.g. project*.",
}
_OFFSET = {
    "type": "integer",
    "minimum": 0,
    "default": 0,
    "description": "Character offset to start at.",
}
_MAX_CHARS = {
    "type": "integer",
    "minimum": 1,
    "description": "Maximum characters to return; everything when omitted.",
}
_TAGS = {
    "type": "array",
    "items": {"type": "string"},
    "description": (
        "Complete replacement tag set. An exact title wins; otherwise case is ignored."
    ),
}
_EDITABLE_PROPERTIES: JsonObject = {
    "title": {"type": "string", "description": "Note title."},
    "body": {"type": "string", "description": "Markdown note body."},
    "body_html": {"type": "string", "description": "HTML note body converted by Joplin."},
    "base_url": {"type": "string", "description": "Base URL for relative links in body_html."},
    "image_data_url": {"type": "string", "description": "Image data URL attached by Joplin."},
    "crop_rect": {"type": "string", "description": "Joplin image crop rectangle JSON."},
    "parent_id": {"type": "string", "description": "Destination notebook ID."},
    "tags": _TAGS,
    "author": {"type": "string"},
    "source_url": {"type": "string"},
    "source": {"type": "string"},
    "source_application": {"type": "string"},
    "application_data": {"type": "string"},
    "user_data": {"type": "string"},
    "is_todo": {"type": "boolean"},
    "todo_due": {"type": "integer", "minimum": 0},
    "todo_completed": {"type": "integer", "minimum": 0},
    "user_created_time": {"type": "integer", "minimum": 0},
    "user_updated_time": {"type": "integer", "minimum": 0},
    "latitude": {"type": "number"},
    "longitude": {"type": "number"},
    "altitude": {"type": "number"},
    "order": {"type": "number"},
    "markup_language": {"type": "integer", "minimum": 0},
}
_PARTIAL_EDITS: JsonObject = {
    "append": {
        "type": "string",
        "minLength": 1,
        "description": "Text to add on a new line at the end of the body.",
    },
    "prepend": {
        "type": "string",
        "minLength": 1,
        "description": "Text to add on its own line at the start of the body.",
    },
    "replace_text": {
        "type": "object",
        "description": "Replace one exact passage; fails unless find occurs exactly once.",
        "additionalProperties": False,
        "properties": {
            "find": {"type": "string", "minLength": 1},
            "replace": {"type": "string"},
        },
        "required": ["find", "replace"],
    },
    "add_tags": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Tag titles to attach, created when missing; other tags stay.",
    },
    "remove_tags": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Tag titles to detach; other tags stay.",
    },
}
_ATTACHMENTS = {
    "type": "array",
    "description": "Binary resources to upload and append to the note as Joplin Markdown links.",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "filename": {"type": "string", "minLength": 1},
            "mime": {"type": "string", "minLength": 1},
            "title": {"type": "string"},
            "alt_text": {"type": "string"},
            "content_base64": {
                "type": "string",
                "minLength": 1,
                "description": "Base64 content; decoded size is limited to 10 MiB per resource.",
            },
        },
        "required": ["filename", "mime", "content_base64"],
    },
}


class _ToolRegistryBuilder:
    def __init__(self, service: JoplinMcpService) -> None:
        self._service = service

    def _build_tools(self) -> tuple[ToolDefinition, ...]:
        def tool(
            name: str,
            title: str,
            description: str,
            input_schema: JsonObject,
            annotations: JsonObject,
            handler: ToolHandler,
        ) -> ToolDefinition:
            return ToolDefinition(name, title, description, input_schema, annotations, handler)

        read_only = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}
        write = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True}
        destructive = {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": True,
        }
        permanent_destructive = {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": True,
        }
        return (
            tool(
                "joplin_list_notebooks",
                "List Joplin notebooks",
                "List notebooks and their parent relationships. Use this to obtain parent_id values.",
                _object_schema(
                    {
                        **_PAGING,
                        "title": _TITLE_FILTER,
                        "include_note_counts": {
                            "type": "boolean",
                            "default": False,
                            "description": "Add note_count, the active notes directly inside.",
                        },
                        "include_deleted": {"type": "boolean", "default": False},
                    }
                ),
                read_only,
                self._service.list_notebooks,
            ),
            tool(
                "joplin_get_notebook",
                "Read a Joplin notebook",
                "Read notebook metadata, including parent, icon, timestamps, and trash state.",
                _object_schema({"notebook_id": _NOTEBOOK_ID}, required=("notebook_id",)),
                read_only,
                self._get_notebook,
            ),
            tool(
                "joplin_create_notebook",
                "Create a Joplin notebook",
                (
                    "Create a root or nested notebook with metadata. Fails with "
                    "NOTEBOOK_ALREADY_EXISTS when the same title exists under that parent; "
                    "use joplin_update_notebook with the returned ID instead."
                ),
                _object_schema(
                    {
                        "title": {"type": "string", "minLength": 1},
                        "parent_id": {"type": "string"},
                        "icon": {
                            "type": "string",
                            "description": (
                                "JSON-serialized Joplin FolderIcon object: type 1 uses emoji, "
                                "type 2 uses dataUrl, and type 3 uses a Font Awesome name. "
                                "Use an empty string to clear the icon."
                            ),
                        },
                        "user_created_time": {"type": "integer", "minimum": 0},
                        "user_updated_time": {"type": "integer", "minimum": 0},
                    },
                    required=("title",),
                ),
                write,
                self._service.create_notebook,
            ),
            tool(
                "joplin_update_notebook",
                "Update a Joplin notebook",
                "Rename, move, or update metadata of a notebook.",
                _object_schema(
                    {
                        "notebook_id": _NOTEBOOK_ID,
                        "title": {"type": "string", "minLength": 1},
                        "parent_id": {"type": "string"},
                        "icon": {
                            "type": "string",
                            "description": (
                                "JSON-serialized Joplin FolderIcon object: type 1 uses emoji, "
                                "type 2 uses dataUrl, and type 3 uses a Font Awesome name. "
                                "Use an empty string to clear the icon."
                            ),
                        },
                        "user_created_time": {"type": "integer", "minimum": 0},
                        "user_updated_time": {"type": "integer", "minimum": 0},
                    },
                    required=("notebook_id",),
                ),
                write,
                self._service.update_notebook,
            ),
            tool(
                "joplin_delete_notebook",
                "Move a Joplin notebook to trash",
                "Move a notebook to Joplin trash. Permanent deletion is not exposed.",
                _object_schema({"notebook_id": _NOTEBOOK_ID}, required=("notebook_id",)),
                destructive,
                self._delete_notebook,
            ),
            tool(
                "joplin_restore_notebook",
                "Restore a Joplin notebook",
                "Restore a trashed notebook by clearing its deleted state.",
                _object_schema({"notebook_id": _NOTEBOOK_ID}, required=("notebook_id",)),
                write,
                self._restore_notebook,
            ),
            tool(
                "joplin_list_notebook_notes",
                "List notes in a Joplin notebook",
                "List notes directly contained in one notebook.",
                _object_schema(
                    {"notebook_id": _NOTEBOOK_ID, **_NOTE_LISTING}, required=("notebook_id",)
                ),
                read_only,
                self._service.list_notebook_notes,
            ),
            tool(
                "joplin_list_notes",
                "List Joplin notes",
                "List note IDs and core metadata without loading note bodies.",
                _object_schema(_NOTE_LISTING),
                read_only,
                self._service.list_notes,
            ),
            tool(
                "joplin_get_note",
                "Read a Joplin note",
                (
                    "Read Markdown body, tags, notebook, timestamps, todo fields, and source "
                    "metadata. For a long note request the outline first, then one section, or "
                    "page through the body with offset and max_chars."
                ),
                _object_schema(
                    {
                        "note_id": _NOTE_ID,
                        "outline": {
                            "type": "boolean",
                            "default": False,
                            "description": "Return heading paths and sizes instead of the body.",
                        },
                        "section": {
                            "type": "string",
                            "minLength": 1,
                            "description": (
                                "Return only this section with its subsections: a path from the "
                                "outline or search results such as 1.2, or its heading text. "
                                "Path 0 is the text before the first heading."
                            ),
                        },
                        "offset": _OFFSET,
                        "max_chars": _MAX_CHARS,
                    },
                    required=("note_id",),
                ),
                read_only,
                self._service.get_note,
            ),
            tool(
                "joplin_get_notes",
                "Read several Joplin notes",
                (
                    "Read up to 20 notes in one call, for example search results. The bodies "
                    "share one character budget; continue a note whose body_range has_more with "
                    "joplin_get_note. Unknown and locked IDs are listed separately."
                ),
                _object_schema(
                    {
                        "note_ids": {
                            "type": "array",
                            "items": _NOTE_ID,
                            "description": "From 1 to 20 note IDs.",
                        },
                        "max_chars": {
                            "type": "integer",
                            "minimum": 1,
                            "default": DEFAULT_BATCH_CHARS,
                            "description": "Character budget shared by all bodies.",
                        },
                    },
                    required=("note_ids",),
                ),
                read_only,
                self._service.get_notes,
            ),
            tool(
                "joplin_list_note_changes",
                "List changes to Joplin notes",
                (
                    "List the latest change of each note (created, updated, trashed, or permanently "
                    "deleted), oldest first, for as long as Joplin keeps its change log (up to 90 days). Pass the returned "
                    "cursor to continue, or later to see only what changed since. A deleted note "
                    "has only its ID; its history may still be readable."
                ),
                _object_schema(
                    {
                        "cursor": {
                            "type": "string",
                            "minLength": 1,
                            "description": "Cursor from an earlier call; omit to start at the oldest.",
                        },
                        "since": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Skip changes before this Unix time in milliseconds.",
                        },
                    }
                ),
                read_only,
                self._service.list_note_changes,
            ),
            tool(
                "joplin_list_note_revisions",
                "List versions of a Joplin note",
                (
                    "List the saved versions in the note history, newest first, including those of "
                    "a deleted note. Joplin saves versions periodically and keeps them for a "
                    "limited time, so recent edits may not be listed yet."
                ),
                _object_schema({"note_id": _NOTE_ID, **_PAGING}, required=("note_id",)),
                read_only,
                self._service.list_note_revisions,
            ),
            tool(
                "joplin_get_note_revision",
                "Read a version of a Joplin note",
                (
                    "Read the title, body, and metadata a note had in one saved version. To "
                    "restore it, write the text back with joplin_update_note."
                ),
                _object_schema(
                    {
                        "revision_id": {
                            "type": "string",
                            "minLength": 1,
                            "description": "Revision ID from joplin_list_note_revisions.",
                        },
                        "offset": _OFFSET,
                        "max_chars": _MAX_CHARS,
                    },
                    required=("revision_id",),
                ),
                read_only,
                self._service.get_note_revision,
            ),
            tool(
                "joplin_delete_note_history",
                "Delete the history of a Joplin note",
                (
                    "Permanently delete every saved version of a note, for example to remove a "
                    "leaked secret; this cannot be undone. The current text stays, so remove the "
                    "secret from it first. Use only when the user explicitly asks for it."
                ),
                _object_schema({"note_id": _NOTE_ID}, required=("note_id",)),
                permanent_destructive,
                self._delete_note_history,
            ),
            tool(
                "joplin_create_note",
                "Create a Joplin note",
                (
                    "Create a Markdown note with tags and metadata. Choose the destination by "
                    "parent_id or notebook_title; the latter finds or creates a root notebook "
                    "and defaults to MCP Notes. NOTE_ALREADY_EXISTS returns an existing ID; "
                    "use joplin_update_note instead."
                ),
                _object_schema(
                    {
                        **_EDITABLE_PROPERTIES,
                        "attachments": _ATTACHMENTS,
                        "notebook_title": {
                            "type": "string",
                            "minLength": 1,
                            "description": (
                                "Root notebook title to find or create when parent_id is omitted."
                            ),
                        },
                    },
                    required=("title",),
                ),
                write,
                self._service.create_note,
            ),
            tool(
                "joplin_update_note",
                "Update a Joplin note",
                (
                    "Update only supplied content or metadata fields. Prefer append, prepend, or "
                    "replace_text to sending a whole body for a small change; they combine with "
                    "each other but not with body. tags replaces the complete tag set, while "
                    "add_tags and remove_tags change single tags."
                ),
                _object_schema(
                    {"note_id": _NOTE_ID, **_EDITABLE_PROPERTIES, **_PARTIAL_EDITS},
                    required=("note_id",),
                ),
                write,
                self._service.update_note,
            ),
            tool(
                "joplin_delete_note",
                "Move a Joplin note to trash",
                "Move a note to Joplin trash. Permanent deletion is not exposed.",
                _object_schema({"note_id": _NOTE_ID}, required=("note_id",)),
                destructive,
                self._delete_note,
            ),
            tool(
                "joplin_restore_note",
                "Restore a Joplin note",
                "Restore a trashed note by clearing its deleted state.",
                _object_schema({"note_id": _NOTE_ID}, required=("note_id",)),
                write,
                self._restore_note,
            ),
            tool(
                "joplin_search_notes",
                "Search Joplin notes",
                (
                    "Search notes by keywords, most relevant first. Each result has a snippet "
                    "and, when the body matched, the section to read with joplin_get_note. "
                    "Read several results with joplin_get_notes. It matches words, not "
                    "meaning: use two or three distinctive terms, and before concluding that "
                    "nothing exists retry with synonyms, shortened word stems and the other "
                    "languages the notes may use."
                ),
                _object_schema(
                    {
                        "query": {
                            "type": "string",
                            "minLength": 1,
                            "description": (
                                "Joplin search syntax. Every term must appear unless the query "
                                "starts with any:1, which matches any of them, e.g. "
                                "any:1 invoice receipt bill. A term matches from the start of "
                                "a word, never the middle: end a shortened word with * to "
                                "cover its other forms, e.g. migrat*. Quote an exact phrase, "
                                "narrow with title:, body:, tag: or notebook:, and exclude "
                                "with -term. Filters also work alone: type:todo iscompleted:0, "
                                "due:day+7, created:20260131, updated:day-7 (on or after; also "
                                "week-, month-, year-), resource:image/* and sourceurl:. Keep "
                                "queries short; a whole sentence rarely matches."
                            ),
                        },
                        "limit": {**_LIMIT, "default": 50},
                        "page": _PAGE,
                    },
                    required=("query",),
                ),
                read_only,
                self._service.search_notes,
            ),
            tool(
                "joplin_list_tags",
                "List Joplin tags",
                "List tag IDs, titles, and timestamps.",
                _object_schema({**_PAGING, "title": _TITLE_FILTER}),
                read_only,
                self._service.list_tags,
            ),
            tool(
                "joplin_get_tag",
                "Read a Joplin tag",
                "Read one tag and its metadata.",
                _object_schema({"tag_id": _TAG_ID}, required=("tag_id",)),
                read_only,
                self._get_tag,
            ),
            tool(
                "joplin_create_tag",
                "Create a Joplin tag",
                (
                    "Create a tag. Fails with TAG_ALREADY_EXISTS when its normalized title "
                    "exists; use joplin_update_tag with the returned ID instead."
                ),
                _object_schema({"title": {"type": "string", "minLength": 1}}, required=("title",)),
                write,
                self._create_tag,
            ),
            tool(
                "joplin_update_tag",
                "Rename a Joplin tag",
                "Update the title of a tag.",
                _object_schema(
                    {"tag_id": _TAG_ID, "title": {"type": "string", "minLength": 1}},
                    required=("tag_id", "title"),
                ),
                write,
                self._service.update_tag,
            ),
            tool(
                "joplin_delete_tag",
                "Delete a Joplin tag",
                "Permanently delete a tag and its note associations; Joplin has no tag trash.",
                _object_schema({"tag_id": _TAG_ID}, required=("tag_id",)),
                permanent_destructive,
                self._delete_tag,
            ),
            tool(
                "joplin_list_tag_notes",
                "List notes with a Joplin tag",
                "List notes associated with one tag.",
                _object_schema({"tag_id": _TAG_ID, **_PAGING}, required=("tag_id",)),
                read_only,
                self._service.list_tag_notes,
            ),
            tool(
                "joplin_add_tag_to_note",
                "Add a Joplin tag to a note",
                "Attach one tag without replacing the note's other tags.",
                _object_schema(
                    {"tag_id": _TAG_ID, "note_id": _NOTE_ID},
                    required=("tag_id", "note_id"),
                ),
                write,
                self._service.add_tag_to_note,
            ),
            tool(
                "joplin_remove_tag_from_note",
                "Remove a Joplin tag from a note",
                "Detach one tag without changing the note's other tags.",
                _object_schema(
                    {"tag_id": _TAG_ID, "note_id": _NOTE_ID},
                    required=("tag_id", "note_id"),
                ),
                write,
                self._service.remove_tag_from_note,
            ),
            tool(
                "joplin_list_resources",
                "List Joplin resources",
                "List attachment metadata without downloading binary content.",
                _object_schema(_PAGING),
                read_only,
                self._service.list_resources,
            ),
            tool(
                "joplin_get_resource",
                "Read Joplin resource metadata",
                (
                    "Read attachment metadata without downloading binary content. Set "
                    "include_ocr_text to read the text Joplin recognized in an image or PDF."
                ),
                _object_schema(
                    {
                        "resource_id": _RESOURCE_ID,
                        "include_ocr_text": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Add the recognized text. It is empty until Joplin Desktop has "
                                "processed the file; ocr_status 2 means done."
                            ),
                        },
                        "offset": _OFFSET,
                        "max_chars": _MAX_CHARS,
                    },
                    required=("resource_id",),
                ),
                read_only,
                self._service.get_resource,
            ),
            tool(
                "joplin_read_image",
                "View a Joplin image",
                (
                    "Show a PNG, JPEG, GIF, or WebP attachment as an image so its content can be "
                    "described. Use joplin_read_resource for the file itself."
                ),
                _object_schema({"resource_id": _RESOURCE_ID}, required=("resource_id",)),
                read_only,
                self._read_image,
            ),
            tool(
                "joplin_read_resource",
                "Read Joplin resource content",
                "Read attachment metadata and up to 10 MiB of content encoded as base64.",
                _object_schema({"resource_id": _RESOURCE_ID}, required=("resource_id",)),
                read_only,
                self._read_resource,
            ),
            tool(
                "joplin_create_resource",
                "Create a Joplin resource",
                (
                    "Upload a binary attachment from base64 content using the Joplin multipart "
                    "API. Fails with RESOURCE_ALREADY_EXISTS for a matching resource title; use "
                    "joplin_update_resource with the returned ID instead."
                ),
                _object_schema(
                    {
                        "filename": {"type": "string", "minLength": 1},
                        "mime": {"type": "string", "minLength": 1},
                        "title": {"type": "string"},
                        "content_base64": {"type": "string", "minLength": 1},
                    },
                    required=("filename", "mime", "content_base64"),
                ),
                write,
                self._service.create_resource,
            ),
            tool(
                "joplin_update_resource",
                "Update a Joplin resource",
                "Update attachment metadata and optionally replace its base64 binary content.",
                _object_schema(
                    {
                        "resource_id": _RESOURCE_ID,
                        "filename": {"type": "string", "minLength": 1},
                        "mime": {"type": "string", "minLength": 1},
                        "title": {"type": "string", "minLength": 1},
                        "content_base64": {"type": "string", "minLength": 1},
                    },
                    required=("resource_id",),
                ),
                write,
                self._service.update_resource,
            ),
            tool(
                "joplin_delete_resource",
                "Delete a Joplin resource",
                "Permanently delete an attachment; Joplin has no resource trash.",
                _object_schema({"resource_id": _RESOURCE_ID}, required=("resource_id",)),
                permanent_destructive,
                self._delete_resource,
            ),
            tool(
                "joplin_list_note_resources",
                "List resources in a Joplin note",
                "List attachment metadata referenced by one note.",
                _object_schema({"note_id": _NOTE_ID, **_PAGING}, required=("note_id",)),
                read_only,
                self._service.list_note_resources,
            ),
            tool(
                "joplin_list_resource_notes",
                "List notes using a Joplin resource",
                "List notes that reference one attachment.",
                _object_schema(
                    {"resource_id": _RESOURCE_ID, **_PAGING},
                    required=("resource_id",),
                ),
                read_only,
                self._service.list_resource_notes,
            ),
        )

    @staticmethod
    def _single_value(
        arguments: Mapping[str, object],
        name: str,
        handler: Callable[[object], JsonObject],
    ) -> JsonObject:
        unknown = set(arguments) - {name}
        if unknown:
            raise ToolServiceError(
                f"unsupported argument(s): {', '.join(sorted(unknown))}", code="INVALID_ARGUMENT"
            )
        return handler(arguments.get(name))

    def _get_notebook(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "notebook_id", self._service.get_notebook)

    def _delete_notebook(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "notebook_id", self._service.delete_notebook)

    def _restore_notebook(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "notebook_id", self._service.restore_notebook)

    def _delete_note(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "note_id", self._service.delete_note)

    def _delete_note_history(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "note_id", self._service.delete_note_history)

    def _restore_note(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "note_id", self._service.restore_note)

    def _get_tag(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "tag_id", self._service.get_tag)

    def _create_tag(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "title", self._service.create_tag)

    def _delete_tag(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "tag_id", self._service.delete_tag)

    def _read_image(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "resource_id", self._service.read_image)

    def _read_resource(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "resource_id", self._service.read_resource)

    def _delete_resource(self, arguments: Mapping[str, object]) -> JsonObject:
        return self._single_value(arguments, "resource_id", self._service.delete_resource)


def build_tool_registry(service: JoplinMcpService) -> ToolRegistry:
    """Build the one registry shared by every MCP transport."""
    return ToolRegistry(_ToolRegistryBuilder(service)._build_tools())
