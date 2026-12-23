"""MCP Streamable HTTP lifecycle, note tools, resilience, and authorization."""

from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from joplin_md_sync.api import JoplinClient
from joplin_md_sync.cli import build_parser
from joplin_md_sync.errors import ApiError
from joplin_md_sync.mcp_server import (
    MAX_REQUEST_BYTES,
    MCP_PROTOCOL_VERSION,
    BearerTokenSource,
    McpDispatcher,
    McpHttpServer,
)
from joplin_md_sync.mcp_service import JoplinMcpService
from tests.helpers import TOKEN, WorkspaceTestCase, run_cli

EXPECTED_MCP_TOOLS = {
    "joplin_list_notebooks",
    "joplin_get_notebook",
    "joplin_create_notebook",
    "joplin_update_notebook",
    "joplin_delete_notebook",
    "joplin_restore_notebook",
    "joplin_list_notebook_notes",
    "joplin_list_notes",
    "joplin_get_note",
    "joplin_get_notes",
    "joplin_list_note_changes",
    "joplin_list_note_revisions",
    "joplin_get_note_revision",
    "joplin_delete_note_history",
    "joplin_create_note",
    "joplin_update_note",
    "joplin_delete_note",
    "joplin_restore_note",
    "joplin_search_notes",
    "joplin_list_tags",
    "joplin_get_tag",
    "joplin_create_tag",
    "joplin_update_tag",
    "joplin_delete_tag",
    "joplin_list_tag_notes",
    "joplin_add_tag_to_note",
    "joplin_remove_tag_from_note",
    "joplin_list_resources",
    "joplin_get_resource",
    "joplin_read_resource",
    "joplin_read_image",
    "joplin_create_resource",
    "joplin_update_resource",
    "joplin_delete_resource",
    "joplin_list_note_resources",
    "joplin_list_resource_notes",
}


class McpHttpTest(WorkspaceTestCase):
    server_factory = staticmethod(McpHttpServer)

    def setUp(self) -> None:
        super().setUp()
        self.available = True

        def client_factory() -> JoplinClient:
            if not self.available:
                raise ApiError("Joplin is temporarily unavailable")
            return JoplinClient(
                self.server.base_url, TOKEN, timeout=0.2, retries=1, backoff_base=0.001
            )

        service = JoplinMcpService(client_factory, availability_timeout=0, retry_delay=0.001)
        self.dispatcher = McpDispatcher(service)
        self.httpd = self.server_factory(("127.0.0.1", 0), self.dispatcher)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_mcp)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"

    def _stop_mcp(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def request(
        self,
        payload: dict[str, Any] | None = None,
        *,
        method: str = "POST",
        headers: dict[str, str] | None = None,
        url: str | None = None,
    ) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        }
        if headers:
            request_headers.update(headers)
        req = urllib.request.Request(
            url or self.url, data=data, method=method, headers=request_headers
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                raw = response.read()
                body = json.loads(raw) if raw else None
                return response.status, body, dict(response.headers.items())
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            body = json.loads(raw) if raw else None
            return exc.code, body, dict(exc.headers.items())

    def call_tool(self, request_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        status, body, _ = self.request(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        self.assertEqual(status, 200)
        assert body is not None
        return body["result"]

    def test_lifecycle_and_transport_contract(self) -> None:
        status, body, _ = self.request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            }
        )
        self.assertEqual(status, 200)
        assert body is not None
        self.assertEqual(body["result"]["protocolVersion"], MCP_PROTOCOL_VERSION)
        self.assertIn("tools", body["result"]["capabilities"])
        self.assertIn(
            "Create tools reject an existing natural identity", body["result"]["instructions"]
        )
        self.assertIn("update tool", body["result"]["instructions"])

        status, body, _ = self.request({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body), (202, None))

        status, body, _ = self.request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        self.assertEqual(status, 200)
        assert body is not None
        tools = body["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, EXPECTED_MCP_TOOLS)
        self.assertTrue(all(tool["inputSchema"]["type"] == "object" for tool in tools))
        by_name = {tool["name"]: tool for tool in tools}
        for name in (
            "joplin_delete_note",
            "joplin_delete_notebook",
            "joplin_delete_tag",
            "joplin_delete_resource",
        ):
            self.assertTrue(by_name[name]["annotations"]["destructiveHint"])
        self.assertFalse(by_name["joplin_create_note"]["annotations"]["destructiveHint"])

        status, _, headers = self.request(method="GET")
        self.assertEqual(status, 405)
        self.assertEqual(headers["Allow"], "POST")

    def test_note_crud_metadata_tags_and_search(self) -> None:
        listed = self.call_tool(1, "joplin_list_notes", {"limit": 10})
        self.assertFalse(listed["isError"])
        self.assertEqual(listed["structuredContent"]["count"], 2)

        read = self.call_tool(2, "joplin_get_note", {"note_id": self.note_k8s})
        note = read["structuredContent"]["note"]
        self.assertEqual(note["body"], "# Cluster\n\nline one\n")
        self.assertEqual(note["metadata"]["tags"], ["homelab"])
        self.assertEqual(note["metadata"]["notebook"]["title"], "Work")

        created = self.call_tool(
            3,
            "joplin_create_note",
            {
                "title": "MCP created note",
                "body": "searchable sentinel",
                "parent_id": self.folder_work,
                "tags": ["Automation", "homelab"],
                "author": "Agent",
            },
        )
        self.assertFalse(created["isError"])
        created_note = created["structuredContent"]["note"]
        note_id = created_note["id"]
        self.assertEqual(created_note["metadata"]["tags"], ["Automation", "homelab"])
        self.assertEqual(created_note["metadata"]["author"], "Agent")

        updated = self.call_tool(
            4,
            "joplin_update_note",
            {
                "note_id": note_id,
                "title": "MCP updated note",
                "body": "updated searchable sentinel",
                "tags": ["updated"],
                "is_todo": True,
            },
        )
        updated_note = updated["structuredContent"]["note"]
        self.assertEqual(updated_note["metadata"]["tags"], ["updated"])
        self.assertEqual(updated_note["metadata"]["is_todo"], 1)

        searched = self.call_tool(
            5, "joplin_search_notes", {"query": "searchable sentinel", "limit": 10}
        )
        results = searched["structuredContent"]["notes"]
        self.assertEqual([item["id"] for item in results], [note_id])

        deleted = self.call_tool(6, "joplin_delete_note", {"note_id": note_id})
        self.assertTrue(deleted["structuredContent"]["trashed"])
        self.assertGreater(self.server.store.notes[note_id]["deleted_time"], 0)

        restored = self.call_tool(7, "joplin_restore_note", {"note_id": note_id})
        self.assertFalse(restored["structuredContent"]["already_active"])
        self.assertEqual(self.server.store.notes[note_id]["deleted_time"], 0)

    def _ok(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.call_tool(1, name, arguments)
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def _error(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.call_tool(1, name, arguments)
        self.assertTrue(result["isError"], result)
        return result["structuredContent"]["error"]

    def test_lists_page_through_every_object_and_filter_titles(self) -> None:
        store = self.server.store
        folder = store.add_folder("Paged")
        notes = [store.add_note(f"n{i}", "", folder) for i in range(5)]
        tags = [store.add_tag(f"paged-{i}") for i in range(3)]
        resources = [store.add_resource(b"x", filename=f"{i}.bin") for i in range(3)]
        links = " ".join(f":/{item}" for item in resources)
        linked = store.add_note("linked", links, store.add_folder("Links"))
        for note in notes:
            store.tag_note(tags[0], note)
            store.notes[note]["body"] = f"[r](:/{resources[0]})"

        def collect(name: str, key: str, arguments: dict[str, Any]) -> list[str]:
            found: list[str] = []
            page = 1
            while True:
                result = self._ok(name, {**arguments, "limit": 2, "page": page})
                self.assertEqual(result["page"], page)
                found += [item["id"] for item in result[key]]
                if not result["has_more"]:
                    return found
                page += 1

        for name, key, arguments, expected in (
            ("joplin_list_notebooks", "notebooks", {}, set(store.folders)),
            ("joplin_list_notes", "notes", {}, set(store.notes)),
            ("joplin_list_notebook_notes", "notes", {"notebook_id": folder}, set(notes)),
            ("joplin_list_tags", "tags", {}, set(store.tags)),
            ("joplin_list_tags", "tags", {"title": "PAGED-*"}, set(tags)),
            ("joplin_list_tag_notes", "notes", {"tag_id": tags[0]}, set(notes)),
            ("joplin_list_resources", "resources", {}, set(store.resources)),
            ("joplin_list_note_resources", "resources", {"note_id": linked}, set(resources)),
            (
                "joplin_list_resource_notes",
                "notes",
                {"resource_id": resources[0]},
                {*notes, linked},
            ),
            ("joplin_search_notes", "notes", {"query": "[r]"}, set(notes)),
        ):
            with self.subTest(tool=name, arguments=arguments):
                found = collect(name, key, arguments)
                self.assertEqual(len(found), len(expected))
                self.assertEqual(set(found), expected)

        recent = self._ok(
            "joplin_list_notes", {"order_by": "updated_time", "order_dir": "desc", "limit": 1}
        )
        self.assertEqual(recent["notes"][0]["id"], linked)

        store.folders[store.add_folder("Pagoda")]["deleted_time"] = 1
        matches = self._ok("joplin_list_notebooks", {"title": "pag*", "include_note_counts": True})
        self.assertEqual(
            [(item["id"], item["note_count"]) for item in matches["notebooks"]], [(folder, 5)]
        )
        trashed = self._ok("joplin_list_notebooks", {"title": "pag*", "include_deleted": True})
        self.assertEqual(trashed["count"], 2)
        for arguments in ({"page": 0}, {"order_by": "body"}, {"order_dir": "up"}):
            self.assertEqual(
                self._error("joplin_list_notes", arguments)["code"], "INVALID_ARGUMENT"
            )

    def test_note_outline_sections_and_batch_reads(self) -> None:
        store = self.server.store
        body = "intro\n\n# One\nfirst\n## Deep\nneedle here\n# Two\nsecond\n"
        note = store.add_note("Long", body, self.folder_work)

        outline = self._ok("joplin_get_note", {"note_id": note, "outline": True})["note"]
        self.assertNotIn("body", outline)
        self.assertEqual([item["path"] for item in outline["outline"]], ["0", "1", "1.1", "2"])
        self.assertEqual(outline["body_chars"], len(body))

        hit = self._ok("joplin_search_notes", {"query": "needle"})["notes"][0]
        self.assertNotIn("body", hit)
        self.assertIn("needle here", hit["snippet"])
        self.assertEqual((hit["section"], hit["section_heading"]), ("1.1", "Deep"))
        section = self._ok("joplin_get_note", {"note_id": note, "section": hit["section"]})["note"]
        self.assertEqual(section["body"], "## Deep\nneedle here\n")
        self.assertFalse(section["body_range"]["has_more"])

        window = self._ok("joplin_get_note", {"note_id": note, "offset": 7, "max_chars": 5})
        self.assertEqual(window["note"]["body"], "# One")
        self.assertTrue(window["note"]["body_range"]["has_more"])
        self.assertEqual(
            self._error("joplin_get_note", {"note_id": note, "section": "9"})["code"],
            "SECTION_NOT_FOUND",
        )
        self.assertEqual(
            self._error("joplin_get_note", {"note_id": note, "outline": True, "section": "1"})[
                "code"
            ],
            "INVALID_ARGUMENT",
        )

        short = store.add_note("Short", "tiny", self.folder_work)
        batch = self._ok(
            "joplin_get_notes", {"note_ids": [note, short, "missing", note], "max_chars": 24}
        )
        self.assertEqual([item["body"] for item in batch["notes"]], [body[:20], "tiny"])
        self.assertEqual([item["body_range"]["has_more"] for item in batch["notes"]], [True, False])
        self.assertEqual(batch["notes"][0]["notebook_title"], "Work")
        self.assertEqual(batch["not_found"], ["missing"])
        for note_ids in ([], [str(index) for index in range(21)]):
            self.assertEqual(
                self._error("joplin_get_notes", {"note_ids": note_ids})["code"], "INVALID_ARGUMENT"
            )

    def test_partial_note_edits_keep_the_rest_of_the_note(self) -> None:
        store = self.server.store
        note = store.add_note("Edit", "a\nb\nb", self.folder_work)
        store.tag_note(store.add_tag("keep"), note)
        store.tag_note(store.add_tag("drop"), note)
        edited = self._ok(
            "joplin_update_note",
            {
                "note_id": note,
                "prepend": "top",
                "append": "end",
                "replace_text": {"find": "a", "replace": "A"},
                "add_tags": ["New"],
                "remove_tags": ["drop"],
            },
        )["note"]
        self.assertEqual(edited["body"], "top\nA\nb\nb\nend")
        self.assertEqual(edited["metadata"]["tags"], ["New", "keep"])
        for arguments, code in (
            ({"replace_text": {"find": "b", "replace": ""}}, "TEXT_AMBIGUOUS"),
            ({"replace_text": {"find": "zzz", "replace": ""}, "title": "X"}, "TEXT_NOT_FOUND"),
            ({"append": "x", "body": "y"}, "INVALID_ARGUMENT"),
            ({"tags": [], "add_tags": ["x"]}, "INVALID_ARGUMENT"),
            ({"add_tags": ["x"], "remove_tags": ["x"]}, "INVALID_ARGUMENT"),
        ):
            with self.subTest(arguments=arguments):
                error = self._error("joplin_update_note", {"note_id": note, **arguments})
                self.assertEqual(error["code"], code)
        self.assertEqual(store.notes[note]["body"], "top\nA\nb\nb\nend")
        self.assertEqual(store.notes[note]["title"], "Edit")

    def test_tags_keep_their_case_and_match_without_it(self) -> None:
        store = self.server.store
        project = store.add_tag("Project")
        lower, upper = store.add_tag("проект"), store.add_tag("Проект")
        note = store.add_note("Tagged", "", self.folder_work)
        self._ok("joplin_update_note", {"note_id": note, "tags": ["проект", "Проект"]})
        self.assertLessEqual({(lower, note), (upper, note)}, store.note_tags)
        self._ok("joplin_update_note", {"note_id": note, "remove_tags": ["проект"]})
        self.assertEqual({tag for tag, _ in store.note_tags if _ == note}, {upper})
        found = self._ok("joplin_list_tags", {"title": "ПРО*"})
        self.assertEqual({item["id"] for item in found["tags"]}, {lower, upper})
        self.assertEqual(self._ok("joplin_list_tags", {"title": "pro_ect"})["count"], 0)
        tagged = self._ok(
            "joplin_update_note", {"note_id": note, "tags": ["project", "Проект", "Fresh", "FRESH"]}
        )["note"]
        self.assertEqual(tagged["metadata"]["tags"], ["Fresh", "Project", "Проект"])
        self.assertIn((project, note), store.note_tags)
        self.assertIn((upper, note), store.note_tags)
        self.assertNotIn((lower, note), store.note_tags)
        kept = self._ok("joplin_update_note", {"note_id": note, "tags": ["PROJECT"]})["note"]
        self.assertEqual(kept["metadata"]["tags"], ["Project"])

    def test_note_changes_page_and_tell_trash_from_deletion(self) -> None:
        store = self.server.store
        trashed = store.add_note("Trashed", "", self.folder_work, deleted_time=5)
        rows = [(1, "old")] * 100 + [(1, self.note_k8s), (2, trashed), (3, "gone")]
        store.events = [
            {"id": index, "item_type": 1, "type": kind, "item_id": note, "created_time": index}
            for index, (kind, note) in enumerate(rows, 1)
        ]
        first = self._ok("joplin_list_note_changes", {})
        self.assertEqual((first["count"], first["cursor"], first["has_more"]), (100, "100", True))
        rest = self._ok("joplin_list_note_changes", {"cursor": first["cursor"]})
        self.assertEqual(
            [(item["note_id"], item["change"]) for item in rest["changes"]],
            [(self.note_k8s, "created"), (trashed, "trashed"), ("gone", "deleted")],
        )
        self.assertEqual(rest["changes"][1]["title"], "Trashed")
        self.assertFalse(rest["has_more"])
        # "since" skips whole pages of older changes in one call.
        recent = self._ok("joplin_list_note_changes", {"since": 103})
        self.assertEqual([item["note_id"] for item in recent["changes"]], ["gone"])
        self.assertEqual(
            self._ok("joplin_list_note_changes", {"cursor": recent["cursor"]})["changes"], []
        )
        self.assertEqual(
            self._error("joplin_list_note_changes", {"cursor": "x"})["code"], "INVALID_ARGUMENT"
        )

    def test_note_history_lists_and_rebuilds_versions(self) -> None:
        def insert(text: str) -> str:
            return json.dumps(
                [{"diffs": [[1, text]], "start1": 0, "start2": 0, "length1": 0, "length2": 1}]
            )

        note = self.note_k8s
        for index, (revision, parent) in enumerate((("r1", ""), ("r2", "r1"), ("r3", "gone"))):
            self.server.store.revisions[revision] = {
                "id": revision,
                "parent_id": parent,
                "item_type": 1,
                "item_id": note,
                "item_updated_time": 1000 + index,
                "title_diff": insert(revision) if index == 0 else "[]",
                "body_diff": insert(f"{revision} "),
                "metadata_diff": json.dumps({"new": {"author": revision}, "deleted": []}),
            }
        listed = self._ok("joplin_list_note_revisions", {"note_id": note, "limit": 2})
        self.assertEqual([item["id"] for item in listed["revisions"]], ["r3", "r2"])
        self.assertTrue(listed["has_more"])
        self.assertEqual(
            self._ok("joplin_list_note_revisions", {"note_id": self.folder_work})["count"], 0
        )
        version = self._ok("joplin_get_note_revision", {"revision_id": "r2"})["revision"]
        self.assertEqual((version["title"], version["body"]), ("r1", "r2 r1 "))
        self.assertEqual(version["metadata"], {"author": "r2"})
        for revision, code in (("r3", "REVISION_UNREADABLE"), ("none", "REVISION_NOT_FOUND")):
            error = self._error("joplin_get_note_revision", {"revision_id": revision})
            self.assertEqual((error["code"], error["retryable"]), (code, False))

    def test_history_deletion_is_permanent_and_never_touches_the_note(self) -> None:
        store = self.server.store
        for revision, note in (("a", self.note_k8s), ("b", self.note_k8s), ("c", "gone")):
            store.revisions[revision] = {"id": revision, "item_type": 1, "item_id": note}
        before = dict(store.notes[self.note_k8s])

        store.ignores_note_links = True
        error = self._error("joplin_delete_note_history", {"note_id": self.note_k8s})
        self.assertEqual(error["code"], "JOPLIN_VERSION_UNSUPPORTED")
        self.assertEqual((store.notes[self.note_k8s], len(store.revisions)), (before, 3))

        store.ignores_note_links = False
        result = self._ok("joplin_delete_note_history", {"note_id": self.note_k8s})
        self.assertEqual((result["deleted_revisions"], result["permanent"]), (2, True))
        self.assertEqual((store.notes[self.note_k8s], set(store.revisions)), (before, {"c"}))
        self.assertEqual(
            self._ok("joplin_delete_note_history", {"note_id": "gone"})["deleted_revisions"], 1
        )
        self.assertEqual(
            self._error("joplin_delete_note_history", {"note_id": "gone"})["code"],
            "NOTE_NOT_FOUND",
        )

    def test_concurrent_appends_do_not_lose_text(self) -> None:
        note = self.server.store.add_note("Log", "", self.folder_work)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda index: self.call_tool(
                        index, "joplin_update_note", {"note_id": note, "append": f"line {index}"}
                    ),
                    range(4),
                )
            )
        self.assertFalse(any(result["isError"] for result in results), results)
        self.assertEqual(
            sorted(self.server.store.notes[note]["body"].splitlines()),
            [f"line {index}" for index in range(4)],
        )

    def test_locked_note_is_reported_without_blocking_its_metadata(self) -> None:
        store = self.server.store
        note = store.add_note("Secret", "ciphertext", self.folder_work)
        store.notes[note]["is_locked"] = 1
        error = self._error("joplin_get_note", {"note_id": note})
        self.assertEqual((error["code"], error["retryable"]), ("NOTE_LOCKED", False))
        store.locked_placeholder = True
        self.assertEqual(self._error("joplin_get_note", {"note_id": note})["code"], "NOTE_LOCKED")
        store.locked_placeholder = False
        self.assertEqual(
            self._error("joplin_update_note", {"note_id": note, "append": "x"})["code"],
            "NOTE_LOCKED",
        )
        batch = self._ok("joplin_get_notes", {"note_ids": [note, self.note_k8s]})
        self.assertEqual((batch["locked"], batch["count"]), ([note], 1))
        renamed = self._ok("joplin_update_note", {"note_id": note, "title": "Renamed"})["note"]
        self.assertEqual((renamed["title"], renamed["body"]), ("Renamed", ""))
        self.assertEqual(renamed["metadata"]["is_locked"], 1)
        self.assertTrue(self._ok("joplin_delete_note", {"note_id": note})["trashed"])
        self.assertEqual(store.notes[note]["body"], "ciphertext")

    def test_images_are_viewable_and_ocr_text_is_readable(self) -> None:
        store = self.server.store
        png = b"\x89PNG\r\n\x1a\nimage"
        image = store.add_resource(png, mime="application/octet-stream", filename="scan")
        store.resources[image]["ocr_text"] = "recognized text"
        result = self.call_tool(1, "joplin_read_image", {"resource_id": image})
        self.assertFalse(result["isError"], result)
        text, block = result["content"]
        self.assertEqual((block["type"], block["mimeType"]), ("image", "image/png"))
        self.assertEqual(base64.b64decode(block["data"]), png)
        self.assertNotIn(block["data"], text["text"])
        self.assertEqual(result["structuredContent"]["resource"]["id"], image)

        self.assertNotIn("ocr", self._ok("joplin_get_resource", {"resource_id": image}))
        ocr = self._ok(
            "joplin_get_resource", {"resource_id": image, "include_ocr_text": True, "max_chars": 10}
        )["ocr"]
        self.assertEqual((ocr["text"], ocr["has_more"]), ("recognized", True))
        self.assertEqual(
            self._error("joplin_get_resource", {"resource_id": image, "offset": 1})["code"],
            "INVALID_ARGUMENT",
        )

        text_file = store.add_resource(b"plain", mime="image/png", filename="fake.png")
        self.assertEqual(
            self._error("joplin_read_image", {"resource_id": text_file})["code"],
            "UNSUPPORTED_IMAGE",
        )
        with mock.patch("joplin_md_sync.mcp_service._MAX_IMAGE_BYTES", 4):
            self.assertEqual(
                self._error("joplin_read_image", {"resource_id": image})["code"],
                "RESOURCE_TOO_LARGE",
            )

    def test_notebook_crud_nesting_notes_trash_and_restore(self) -> None:
        created = self.call_tool(
            1,
            "joplin_create_notebook",
            {
                "title": "MCP notebook",
                "icon": json.dumps({"type": 3, "emoji": "", "name": "fas fa-book", "dataUrl": ""}),
            },
        )["structuredContent"]["notebook"]
        notebook_id = created["id"]
        self.assertEqual(created["title"], "MCP notebook")
        self.assertEqual(json.loads(created["icon"])["name"], "fas fa-book")

        read = self.call_tool(2, "joplin_get_notebook", {"notebook_id": notebook_id})[
            "structuredContent"
        ]["notebook"]
        self.assertEqual(read["id"], notebook_id)

        updated = self.call_tool(
            3,
            "joplin_update_notebook",
            {
                "notebook_id": notebook_id,
                "title": "MCP notebook renamed",
                "parent_id": self.folder_work,
            },
        )["structuredContent"]["notebook"]
        self.assertEqual(updated["title"], "MCP notebook renamed")
        self.assertEqual(updated["parent_id"], self.folder_work)

        note = self.call_tool(
            4,
            "joplin_create_note",
            {"title": "Notebook child", "parent_id": notebook_id},
        )["structuredContent"]["note"]
        listed = self.call_tool(5, "joplin_list_notebook_notes", {"notebook_id": notebook_id})[
            "structuredContent"
        ]
        self.assertEqual([item["id"] for item in listed["notes"]], [note["id"]])

        disposable = self.call_tool(
            6, "joplin_create_notebook", {"title": "Disposable MCP notebook"}
        )["structuredContent"]["notebook"]
        disposable_id = disposable["id"]
        deleted = self.call_tool(7, "joplin_delete_notebook", {"notebook_id": disposable_id})[
            "structuredContent"
        ]
        self.assertFalse(deleted["already_trashed"])
        self.assertGreater(self.server.store.folders[disposable_id]["deleted_time"], 0)
        deleted_list = self.call_tool(8, "joplin_list_notebooks", {"include_deleted": True})[
            "structuredContent"
        ]["notebooks"]
        self.assertTrue(any(item["id"] == disposable_id for item in deleted_list))
        restored = self.call_tool(9, "joplin_restore_notebook", {"notebook_id": disposable_id})[
            "structuredContent"
        ]
        self.assertFalse(restored["already_active"])
        self.assertEqual(self.server.store.folders[disposable_id]["deleted_time"], 0)

    def test_create_tools_reject_existing_object_identities(self) -> None:
        def assert_conflict(
            result: dict[str, Any], *, code: str, existing_id: str, update_tool: str
        ) -> None:
            self.assertTrue(result["isError"])
            error = result["structuredContent"]["error"]
            self.assertEqual(error["code"], code)
            self.assertFalse(error["retryable"])
            self.assertEqual(error["details"]["existing_id"], existing_id)
            self.assertEqual(error["details"]["recommended_tool"], update_tool)

        notebook_count = len(self.server.store.folders)
        assert_conflict(
            self.call_tool(1, "joplin_create_notebook", {"title": " work "}),
            code="NOTEBOOK_ALREADY_EXISTS",
            existing_id=self.folder_work,
            update_tool="joplin_update_notebook",
        )
        self.assertEqual(len(self.server.store.folders), notebook_count)

        unicode_notebook_id = self.server.store.add_folder("Café")
        assert_conflict(
            self.call_tool(6, "joplin_create_notebook", {"title": " CAFE\u0301 "}),
            code="NOTEBOOK_ALREADY_EXISTS",
            existing_id=unicode_notebook_id,
            update_tool="joplin_update_notebook",
        )

        note_count = len(self.server.store.notes)
        assert_conflict(
            self.call_tool(
                2,
                "joplin_create_note",
                {"title": " KUBERNETES ", "parent_id": self.folder_work},
            ),
            code="NOTE_ALREADY_EXISTS",
            existing_id=self.note_k8s,
            update_tool="joplin_update_note",
        )
        self.assertEqual(len(self.server.store.notes), note_count)

        duplicate_note_id = self.server.store.add_note(
            "kubernetes",
            "duplicate body",
            self.folder_work,
        )
        duplicate_result = self.call_tool(
            8,
            "joplin_create_note",
            {"title": "Kubernetes", "parent_id": self.folder_work},
        )
        duplicate_error = duplicate_result["structuredContent"]["error"]
        self.assertEqual(duplicate_error["code"], "NOTE_ALREADY_EXISTS")
        self.assertEqual(
            duplicate_error["details"]["existing_ids"],
            sorted((self.note_k8s, duplicate_note_id)),
        )
        self.assertNotIn("existing_id", duplicate_error["details"])

        same_title_elsewhere = self.call_tool(
            3,
            "joplin_create_note",
            {"title": "Kubernetes", "parent_id": self.folder_personal},
        )
        self.assertFalse(same_title_elsewhere["isError"])

        tag_id = next(
            tag_id for tag_id, tag in self.server.store.tags.items() if tag["title"] == "homelab"
        )
        tag_count = len(self.server.store.tags)
        assert_conflict(
            self.call_tool(4, "joplin_create_tag", {"title": " HomeLab "}),
            code="TAG_ALREADY_EXISTS",
            existing_id=tag_id,
            update_tool="joplin_update_tag",
        )
        self.assertEqual(len(self.server.store.tags), tag_count)

        resource_data = b"existing resource"
        replacement_data = b"replacement resource content"
        resource_id = self.server.store.add_resource(
            resource_data,
            filename="existing.bin",
            mime="application/octet-stream",
            title="Existing resource",
        )
        resource_count = len(self.server.store.resources)
        assert_conflict(
            self.call_tool(
                5,
                "joplin_create_resource",
                {
                    "filename": "replacement.bin",
                    "mime": "application/x-replacement",
                    "title": " existing resource ",
                    "content_base64": base64.b64encode(replacement_data).decode("ascii"),
                },
            ),
            code="RESOURCE_ALREADY_EXISTS",
            existing_id=resource_id,
            update_tool="joplin_update_resource",
        )
        self.assertEqual(len(self.server.store.resources), resource_count)

        same_title_nested = self.call_tool(
            7,
            "joplin_create_notebook",
            {"title": "Work", "parent_id": self.folder_personal},
        )
        self.assertFalse(same_title_nested["isError"])

    def test_notebook_title_resolves_only_one_root_destination(self) -> None:
        nested_id = self.server.store.add_folder("Target", parent_id=self.folder_personal)
        created = self.call_tool(
            1,
            "joplin_create_note",
            {"title": "First root note", "notebook_title": " target "},
        )
        self.assertFalse(created["isError"])
        root_id = created["structuredContent"]["note"]["metadata"]["notebook"]["id"]
        self.assertNotEqual(root_id, nested_id)
        self.assertEqual(self.server.store.folders[root_id]["parent_id"], "")

        self.server.store.add_folder("TARGET")
        note_count = len(self.server.store.notes)
        ambiguous = self.call_tool(
            2,
            "joplin_create_note",
            {"title": "Blocked note", "notebook_title": "Target"},
        )
        self.assertTrue(ambiguous["isError"])
        error = ambiguous["structuredContent"]["error"]
        self.assertEqual(error["code"], "NOTEBOOK_PATH_AMBIGUOUS")
        self.assertEqual(len(error["details"]["existing_ids"]), 2)
        self.assertEqual(len(self.server.store.notes), note_count)

    def test_concurrent_note_create_allows_exactly_one_object(self) -> None:
        arguments = {"title": "Concurrent note", "parent_id": self.folder_work}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda request_id: self.call_tool(request_id, "joplin_create_note", arguments),
                    (1, 2),
                )
            )

        self.assertEqual(sum(not result["isError"] for result in results), 1)
        errors = [result["structuredContent"]["error"] for result in results if result["isError"]]
        self.assertEqual([error["code"] for error in errors], ["NOTE_ALREADY_EXISTS"])
        matches = [
            note
            for note in self.server.store.notes.values()
            if note["parent_id"] == self.folder_work and note["title"] == "Concurrent note"
        ]
        self.assertEqual(len(matches), 1)

    def test_create_rejects_matching_trashed_note_and_notebook(self) -> None:
        trashed_notebook_id = self.server.store.add_folder("Archived destination")
        self.server.store.folders[trashed_notebook_id]["deleted_time"] = self.server.store.tick()
        notebook_result = self.call_tool(
            1,
            "joplin_create_notebook",
            {"title": "archived destination"},
        )
        notebook_error = notebook_result["structuredContent"]["error"]
        self.assertEqual(notebook_error["code"], "NOTEBOOK_ALREADY_EXISTS")
        self.assertEqual(notebook_error["details"]["deleted_ids"], [trashed_notebook_id])

        trashed_note_id = self.server.store.add_note(
            "Archived note",
            "old body",
            self.folder_work,
            deleted_time=self.server.store.tick(),
        )
        note_result = self.call_tool(
            2,
            "joplin_create_note",
            {"title": "archived note", "parent_id": self.folder_work},
        )
        note_error = note_result["structuredContent"]["error"]
        self.assertEqual(note_error["code"], "NOTE_ALREADY_EXISTS")
        self.assertEqual(note_error["details"]["deleted_ids"], [trashed_note_id])

    def test_tag_crud_listing_and_note_relations(self) -> None:
        created = self.call_tool(1, "joplin_create_tag", {"title": "MCP Tag"})["structuredContent"]
        tag_id = created["tag"]["id"]
        self.assertTrue(created["created"])

        listed = self.call_tool(2, "joplin_list_tags", {})["structuredContent"]["tags"]
        self.assertTrue(any(item["id"] == tag_id for item in listed))
        read = self.call_tool(3, "joplin_get_tag", {"tag_id": tag_id})["structuredContent"]["tag"]
        self.assertEqual(read["title"], "MCP Tag")

        renamed = self.call_tool(
            4, "joplin_update_tag", {"tag_id": tag_id, "title": "Renamed MCP Tag"}
        )["structuredContent"]["tag"]
        self.assertEqual(renamed["title"], "Renamed MCP Tag")

        attached = self.call_tool(
            5,
            "joplin_add_tag_to_note",
            {"tag_id": tag_id, "note_id": self.note_k8s},
        )["structuredContent"]
        self.assertFalse(attached["already_attached"])
        tag_notes = self.call_tool(6, "joplin_list_tag_notes", {"tag_id": tag_id})[
            "structuredContent"
        ]["notes"]
        self.assertEqual([item["id"] for item in tag_notes], [self.note_k8s])

        removed = self.call_tool(
            7,
            "joplin_remove_tag_from_note",
            {"tag_id": tag_id, "note_id": self.note_k8s},
        )["structuredContent"]
        self.assertTrue(removed["was_attached"])
        deleted = self.call_tool(8, "joplin_delete_tag", {"tag_id": tag_id})["structuredContent"]
        self.assertTrue(deleted["permanent"])
        self.assertNotIn(tag_id, self.server.store.tags)

    def test_resource_crud_content_and_note_relations(self) -> None:
        initial_data = b"resource payload\x00"
        created = self.call_tool(
            1,
            "joplin_create_resource",
            {
                "filename": "payload.bin",
                "mime": "application/octet-stream",
                "title": "MCP payload",
                "content_base64": base64.b64encode(initial_data).decode("ascii"),
            },
        )["structuredContent"]["resource"]
        resource_id = created["id"]
        self.assertEqual(created["size"], len(initial_data))

        read = self.call_tool(2, "joplin_read_resource", {"resource_id": resource_id})[
            "structuredContent"
        ]
        self.assertEqual(base64.b64decode(read["content_base64"]), initial_data)

        replacement = b"updated resource payload"
        updated = self.call_tool(
            3,
            "joplin_update_resource",
            {
                "resource_id": resource_id,
                "title": "Updated payload",
                "content_base64": base64.b64encode(replacement).decode("ascii"),
            },
        )["structuredContent"]["resource"]
        self.assertEqual(updated["title"], "Updated payload")
        self.assertEqual(self.server.store.resource_files[resource_id], replacement)

        self.call_tool(
            4,
            "joplin_update_note",
            {"note_id": self.note_k8s, "body": f"![payload](:/{resource_id})"},
        )
        note_resources = self.call_tool(
            5, "joplin_list_note_resources", {"note_id": self.note_k8s}
        )["structuredContent"]["resources"]
        self.assertEqual([item["id"] for item in note_resources], [resource_id])
        resource_notes = self.call_tool(
            6, "joplin_list_resource_notes", {"resource_id": resource_id}
        )["structuredContent"]["notes"]
        self.assertEqual([item["id"] for item in resource_notes], [self.note_k8s])

        resources = self.call_tool(7, "joplin_list_resources", {})["structuredContent"]["resources"]
        self.assertTrue(any(item["id"] == resource_id for item in resources))
        deleted = self.call_tool(8, "joplin_delete_resource", {"resource_id": resource_id})[
            "structuredContent"
        ]
        self.assertTrue(deleted["permanent"])

    def test_create_note_from_html_and_with_binary_attachments(self) -> None:
        html_note = self.call_tool(
            1,
            "joplin_create_note",
            {
                "title": "HTML MCP note",
                "body_html": "<p>HTML <strong>content</strong></p>",
                "parent_id": self.folder_work,
            },
        )["structuredContent"]["note"]
        self.assertIn("HTML", html_note["body"])

        image_data = b"\x89PNG\r\n\x1a\nsmall-test-image"
        created = self.call_tool(
            2,
            "joplin_create_note",
            {
                "title": "MCP note with attachment",
                "body": "Attached below",
                "parent_id": self.folder_work,
                "attachments": [
                    {
                        "filename": "small.png",
                        "mime": "image/png",
                        "alt_text": "small image",
                        "content_base64": base64.b64encode(image_data).decode("ascii"),
                    }
                ],
            },
        )["structuredContent"]
        note = created["note"]
        resource = created["created_resources"][0]
        self.assertIn(f"![small image](:/{resource['id']})", note["body"])
        self.assertEqual(note["metadata"]["resources"][0]["id"], resource["id"])
        self.assertEqual(self.server.store.resource_files[resource["id"]], image_data)

    def test_joplin_outage_is_retryable_tool_error_and_server_recovers(self) -> None:
        self.available = False
        failed = self.call_tool(1, "joplin_list_notes", {})
        self.assertTrue(failed["isError"])
        self.assertEqual(failed["structuredContent"]["error"]["code"], "API_UNAVAILABLE")
        self.assertTrue(failed["structuredContent"]["error"]["retryable"])

        self.available = True
        recovered = self.call_tool(2, "joplin_list_notes", {})
        self.assertFalse(recovered["isError"])
        self.assertEqual(recovered["structuredContent"]["count"], 2)

    def test_create_note_can_create_its_notebook_and_validates_parent(self) -> None:
        created = self.call_tool(
            1,
            "joplin_create_note",
            {
                "title": "note with automatic notebook",
                "notebook_title": "MCP test notebook",
            },
        )
        note = created["structuredContent"]["note"]
        self.assertEqual(note["metadata"]["notebook"]["title"], "MCP test notebook")

        failed = self.call_tool(
            2,
            "joplin_create_note",
            {"title": "invalid parent", "parent_id": "0" * 32},
        )
        self.assertTrue(failed["isError"])
        self.assertEqual(failed["structuredContent"]["error"]["code"], "NOTEBOOK_NOT_FOUND")

    def test_entity_and_content_validation_errors_are_structured(self) -> None:
        invalid_icon = self.call_tool(
            0,
            "joplin_create_notebook",
            {"title": "invalid icon", "icon": "fas fa-book"},
        )
        self.assertTrue(invalid_icon["isError"])
        self.assertEqual(invalid_icon["structuredContent"]["error"]["code"], "INVALID_ARGUMENT")

        both_bodies = self.call_tool(
            1,
            "joplin_create_note",
            {"title": "invalid bodies", "body": "Markdown", "body_html": "<p>HTML</p>"},
        )
        self.assertTrue(both_bodies["isError"])
        self.assertEqual(both_bodies["structuredContent"]["error"]["code"], "INVALID_ARGUMENT")

        invalid_base64 = self.call_tool(
            2,
            "joplin_create_resource",
            {
                "filename": "bad.bin",
                "mime": "application/octet-stream",
                "content_base64": "not-base64!",
            },
        )
        self.assertTrue(invalid_base64["isError"])
        self.assertEqual(invalid_base64["structuredContent"]["error"]["code"], "INVALID_ARGUMENT")

        missing_id = "0" * 32
        for request_id, tool, key, code in (
            (3, "joplin_get_notebook", "notebook_id", "NOTEBOOK_NOT_FOUND"),
            (4, "joplin_get_tag", "tag_id", "TAG_NOT_FOUND"),
            (5, "joplin_get_resource", "resource_id", "RESOURCE_NOT_FOUND"),
        ):
            failed = self.call_tool(request_id, tool, {key: missing_id})
            self.assertTrue(failed["isError"])
            self.assertEqual(failed["structuredContent"]["error"]["code"], code)

    def test_schema_validation_precedes_side_effects(self) -> None:
        tags = len(self.server.store.tags)
        for request_id, (arguments, message) in enumerate(
            (
                ({}, "$: missing required property: title"),
                ({"title": 1}, "$.title: must be a string"),
                ({"title": "valid", "unexpected": True}, "$: unexpected property: unexpected"),
            )
        ):
            result = self.call_tool(request_id, "joplin_create_tag", arguments)
            self.assertTrue(result["isError"])
            error = result["structuredContent"]["error"]
            self.assertEqual(error["code"], "INVALID_ARGUMENT")
            # Only the shared schema validator words its errors with a JSON path.
            self.assertEqual(error["message"], message)
        self.assertEqual(len(self.server.store.tags), tags)

    def test_request_and_decoded_resource_sizes_are_bounded(self) -> None:
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.httpd.server_address[1], timeout=3
        )
        try:
            connection.putrequest("POST", "/mcp")
            connection.putheader("Accept", "application/json, text/event-stream")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(MAX_REQUEST_BYTES + 1))
            connection.endheaders()
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 413)
        finally:
            connection.close()

        resources = len(self.server.store.resources)
        with mock.patch("joplin_md_sync.mcp_service._MAX_RESOURCE_BYTES", 8):
            oversized = self.call_tool(
                1,
                "joplin_create_resource",
                {
                    "filename": "large.bin",
                    "mime": "application/octet-stream",
                    "content_base64": base64.b64encode(b"x" * 9).decode("ascii"),
                },
            )
        self.assertTrue(oversized["isError"])
        self.assertEqual(oversized["structuredContent"]["error"]["code"], "RESOURCE_TOO_LARGE")
        self.assertEqual(len(self.server.store.resources), resources)

    def raw_status(self, method: str, path: str) -> tuple[int, str | None, bytes]:
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.httpd.server_address[1], timeout=3
        )
        try:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, response.getheader("Allow"), response.read()
        finally:
            connection.close()

    def test_local_health_routes_and_unsupported_methods(self) -> None:
        for path in ("/healthz", "/readyz"):
            status, _, body = self.raw_status("GET", path)
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}), path)
        for method in ("DELETE", "PUT", "PATCH", "OPTIONS", "TRACE"):
            status, allow, _ = self.raw_status(method, "/mcp")
            self.assertEqual((status, allow), (405, "POST"), method)

    def test_removed_actions_routes_are_not_found(self) -> None:
        # joplin-md-sync 1.x served ChatGPT Actions on these routes.
        for path in ("/api/gpt/v1/openapi.json", "/api/gpt/v1/notes"):
            for method in ("GET", "POST"):
                self.assertEqual(self.raw_status(method, path)[0], 404, (method, path))

    def test_rejected_joplin_token_is_a_non_retryable_tool_error(self) -> None:
        def rejected_client() -> JoplinClient:
            return JoplinClient(
                self.server.base_url, "wrong-" + TOKEN, timeout=0.2, retries=1, backoff_base=0.001
            )

        service = JoplinMcpService(rejected_client, availability_timeout=0, retry_delay=0.001)
        httpd = self.server_factory(("127.0.0.1", 0), McpDispatcher(service))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            status, body, _ = self.request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "joplin_list_notes", "arguments": {}},
                },
                url=f"http://127.0.0.1:{httpd.server_address[1]}/mcp",
            )
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)
        self.assertEqual(status, 200)
        assert body is not None
        result = body["result"]
        self.assertTrue(result["isError"])
        error = result["structuredContent"]["error"]
        self.assertEqual((error["code"], error["retryable"]), ("API_AUTH_FAILED", False))
        self.assertNotIn(TOKEN, json.dumps(body))

    def test_http_validation_and_origin_protection(self) -> None:
        payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        status, _, _ = self.request(payload, headers={"Accept": "application/json"})
        self.assertEqual(status, 406)
        status, _, _ = self.request(payload, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        status, body, _ = self.request(payload, headers={"MCP-Protocol-Version": "1900-01-01"})
        self.assertEqual(status, 400)
        assert body is not None
        self.assertIn("Unsupported", body["error"]["message"])

        deeply_nested = b"[" * 10_000 + b"]" * 10_000
        request = urllib.request.Request(
            self.url,
            data=deeply_nested,
            method="POST",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 400)
        caught.exception.read()

        malformed = socket.create_connection(self.httpd.server_address, timeout=2)
        try:
            malformed.sendall(b"GET http://[ HTTP/1.1\r\nHost: localhost\r\n\r\n")
            self.assertIn(b" 400 ", malformed.recv(1024).split(b"\r\n", 1)[0])
        finally:
            malformed.close()
        self.assertEqual(self.request(payload)[0], 200)

    def test_bearer_authentication_and_rotation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mcp-auth-") as tmp:
            token_file = Path(tmp) / "token"
            first_token = "Zmlyc3Qtc2VjcmV0LWZpcnN0LXNlY3JldC0xMjM0NTY3ODkwMTI"
            second_token = "c2Vjb25kLXNlY3JldC1zZWNvbmQtc2VjcmV0LTEyMzQ1Njc4OTA"
            token_file.write_text(first_token + "\n", encoding="utf-8")
            if os.name == "posix":
                token_file.chmod(0o600)
            auth_httpd = self.server_factory(
                ("127.0.0.1", 0),
                self.dispatcher,
                token_source=BearerTokenSource(token_file),
            )
            thread = threading.Thread(target=auth_httpd.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{auth_httpd.server_address[1]}/mcp"
            try:
                payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
                self.assertEqual(self.request(payload, url=url)[0], 401)
                headers = {"Authorization": f"Bearer {first_token}"}
                self.assertEqual(self.request(payload, url=url, headers=headers)[0], 200)
                token_file.write_text(second_token + "\n", encoding="utf-8")
                self.assertEqual(self.request(payload, url=url, headers=headers)[0], 401)
                headers = {"Authorization": f"Bearer {second_token}"}
                self.assertEqual(self.request(payload, url=url, headers=headers)[0], 200)

                raw = json.dumps(payload).encode("utf-8")

                def raw_request(authorizations: tuple[str, ...]) -> int:
                    connection = http.client.HTTPConnection(
                        "127.0.0.1", auth_httpd.server_address[1], timeout=3
                    )
                    try:
                        connection.putrequest("POST", "/mcp")
                        connection.putheader("Accept", "application/json, text/event-stream")
                        connection.putheader("Content-Type", "application/json")
                        connection.putheader("Content-Length", str(len(raw)))
                        for authorization in authorizations:
                            connection.putheader("Authorization", authorization)
                        connection.endheaders(raw)
                        response = connection.getresponse()
                        response.read()
                        return response.status
                    finally:
                        connection.close()

                valid = f"Bearer {second_token}"
                self.assertEqual(raw_request((valid, valid)), 401)
                self.assertEqual(raw_request((valid, "Bearer wrong-token")), 401)
                self.assertEqual(raw_request(("Bearer \x80",)), 401)
                self.assertEqual(self.request(payload, url=url, headers=headers)[0], 200)

                for authorization, expected_status in ((None, 401), (valid, 405)):
                    connection = http.client.HTTPConnection(
                        "127.0.0.1", auth_httpd.server_address[1], timeout=3
                    )
                    try:
                        method_headers = (
                            {} if authorization is None else {"Authorization": authorization}
                        )
                        connection.request("HEAD", "/mcp", headers=method_headers)
                        response = connection.getresponse()
                        response.read()
                        self.assertEqual(response.status, expected_status)
                    finally:
                        connection.close()
            finally:
                auth_httpd.shutdown()
                auth_httpd.server_close()
                thread.join(timeout=2)

    def wait_for_connection_slot(self, server) -> None:
        deadline = time.monotonic() + 1
        while server._request_slots.acquire(blocking=False):
            server._request_slots.release()
            if time.monotonic() >= deadline:
                self.fail("stalled request did not occupy the bounded handler slot")
            time.sleep(0.01)

    def test_pre_auth_connection_count_is_bounded(self) -> None:
        limited = self.server_factory(
            ("127.0.0.1", 0),
            self.dispatcher,
            max_http_connections=1,
            connection_timeout=1,
        )
        thread = threading.Thread(target=limited.serve_forever, daemon=True)
        thread.start()
        stalled = socket.create_connection(limited.server_address, timeout=2)
        stalled.sendall(b"GET /mcp HTTP/1.1\r\nHost: localhost\r\n")
        self.wait_for_connection_slot(limited)

        rejected = socket.create_connection(limited.server_address, timeout=2)
        try:
            rejected.sendall(b"GET /mcp HTTP/1.1\r\nHost: localhost\r\n\r\n")
            try:
                self.assertEqual(rejected.recv(1024), b"")
            except ConnectionError:
                pass
        finally:
            rejected.close()
            stalled.close()

        try:
            payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            url = f"http://127.0.0.1:{limited.server_address[1]}/mcp"
            deadline = time.monotonic() + 2
            while True:
                try:
                    status = self.request(payload, url=url)[0]
                except (ConnectionError, urllib.error.URLError):
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
                    continue
                self.assertEqual(status, 200)
                break
        finally:
            limited.shutdown()
            limited.server_close()
            thread.join(timeout=2)


class McpCliSafetyTest(WorkspaceTestCase):
    seed_remote = False

    def test_non_loopback_bind_requires_flag_and_auth(self) -> None:
        result = run_cli("mcp", "serve", "--host", "0.0.0.0", "--mcp-port", "8765")
        self.assertEqual(result.exit_code, 7)
        self.assertIn("--allow-remote-mcp", result.stdout)

        result = run_cli(
            "mcp",
            "serve",
            "--host",
            "0.0.0.0",
            "--mcp-port",
            "8765",
            "--allow-remote-mcp",
        )
        self.assertEqual(result.exit_code, 7)
        self.assertIn("--auth-token-file", result.stdout)

    def test_capabilities_advertise_mcp(self) -> None:
        result = run_cli("capabilities", "--json")
        self.assertEqual(result.exit_code, 0)
        self.assertIn("mcp serve", result.json["commands"])
        self.assertIn("mcp stdio", result.json["commands"])
        self.assertTrue(result.json["features"]["mcp_streamable_http"])
        self.assertTrue(result.json["features"]["mcp_stdio"])
        self.assertTrue(result.json["features"]["mcp_stdio_token_file"])
        advertised = [*result.json["commands"], *result.json["features"]]
        self.assertEqual([name for name in advertised if "gpt" in name], [])

    def test_removed_actions_options_and_command_are_rejected(self) -> None:
        for argv, message in (
            (("mcp", "serve", "--gpt-actions"), "unrecognized arguments: --gpt-actions"),
            (
                ("mcp", "oauth-check", "--gpt-actions-token-file", "/protected/token"),
                "unrecognized arguments: --gpt-actions-token-file",
            ),
            (("gpt-actions", "export-openapi"), "invalid choice: 'gpt-actions'"),
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
                build_parser().parse_args(list(argv))
            self.assertEqual(raised.exception.code, 2, argv)
            self.assertIn(message, stderr.getvalue())

    def test_serve_rejects_invalid_or_reused_mcp_tokens_before_listen(self) -> None:
        listen = mock.patch(
            "joplin_md_sync.mcp_server.serve_mcp_http",
            side_effect=AssertionError("must fail before listening"),
        )
        with listen, tempfile.TemporaryDirectory(prefix="mcp-token-") as tmp:
            token_file = Path(tmp) / "mcp-token"

            def write(value: str) -> None:
                token_file.write_text(value + "\n", encoding="ascii")
                if os.name == "posix":
                    token_file.chmod(0o600)

            write("c2hvcnQ")
            result = run_cli("mcp", "serve", "--auth-token-file", str(token_file), env=self.env)
            self.assertEqual(result.exit_code, 7)
            self.assertIn("MCP auth token must encode at least 32 bytes", result.stdout)

            reused = "Zmlyc3Qtc2VjcmV0LWZpcnN0LXNlY3JldC0xMjM0NTY3ODkwMTI"
            write(reused)
            result = run_cli(
                "mcp",
                "serve",
                "--auth-token-file",
                str(token_file),
                env={**self.env, "JOPLIN_TOKEN": reused},
            )
            self.assertEqual(result.exit_code, 7)
            self.assertIn("MCP token must differ from the Joplin token", result.stdout)
            self.assertNotIn(reused, result.stdout + result.stderr)


if __name__ == "__main__":
    import unittest

    unittest.main()
