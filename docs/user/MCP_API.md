---
title: "Joplin MCP server tools over stdio and HTTP"
description: "Joplin MCP tool reference: search, read, create and update notes, notebooks, tags and attachments over local stdio or authenticated Streamable HTTP."
---

# MCP API

This is the client-facing tool reference. Its normative registry, lifecycle,
failure, authentication, and resource-limit behavior is defined by the
[agent-interface contract](../contracts/AGENT_INTERFACES.md).

`joplin-md-sync` exposes MCP through local stdio or foreground
[Streamable HTTP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports).
Both transports use the same tools and Joplin Data API service. Neither needs a
sync workspace or reads or writes `.joplin-sync/`.

For hosted Claude or ChatGPT with GitHub login, use the
[connector guide](CLAUDE_CONNECTOR.md). `--github-oauth` enables `/oauth/mcp`
on the existing listener for both assistants; legacy `/mcp` keeps its Bearer
credential.

## Endpoint and transport

### Local stdio

Use stdio when the MCP client and Joplin Desktop run on the same machine. Give
the IDE the native executable path and point `--token-file` at a private file
that holds the Joplin Web Clipper token:

```json
{
  "mcpServers": {
    "joplin": {
      "command": "/absolute/path/to/joplin-md-sync-linux-amd64",
      "args": ["mcp", "stdio", "--token-file", "/home/USER/.config/joplin-md-sync/token"]
    }
  }
}
```

Create the file once, outside synchronized folders, so that only you can read
it (directory `0700`, file `0600`) and the token never reaches shell history:

```bash
install -d -m 0700 ~/.config/joplin-md-sync
(umask 077; read -rs -p 'Joplin token: ' token &&
  printf '%s\n' "$token" > ~/.config/joplin-md-sync/token)
```

On Windows, use the absolute path to `joplin-md-sync-windows-amd64.exe` and a
token file that only your account can access, for example in your user
profile after `icacls FILE /inheritance:r /grant:r "%USERNAME%:(R)"`. Add `"--port", "41185"` to `args` when
Joplin uses a non-default port; otherwise the process connects to
`127.0.0.1:41184`. Joplin must already be running with Web Clipper enabled.

A launcher that exports environment variables can instead set `JOPLIN_TOKEN`
and pass `["mcp", "stdio"]` without a token option. Use exactly one source: a
command-line option together with a non-empty `JOPLIN_TOKEN` stops with a
configuration error instead of choosing one. The
[CLI reference](CLI.md#mcp-stdio-token-file-path-token-token-port-port)
lists the file checks and error cases.

The IDE launches one process, writes newline-delimited JSON-RPC to stdin, and
reads JSON-RPC from stdout. Closing stdin stops the process. No TCP MCP port,
MCP bearer credential, or Markdown workspace is involved. It also exposes no
health or readiness HTTP routes, so the HTTP bearer option is not accepted.
Diagnostics remain on stderr.

Existing configurations with `"--token", "<Joplin Web Clipper token>"` keep
working, but that form stores the token in the IDE configuration, shows it in
the local process list, and some editors copy it into the command lines of the
agents they start. Move such configurations to `--token-file`. The raw-token
form is supported only by `mcp stdio`; other commands keep the
token-file/environment policy.

### Streamable HTTP

`mcp serve` remains the network mode and opens the MCP endpoint at
`http://127.0.0.1:8765/mcp` by default. For headless installation, credentials,
and systemd operations, see [Joplin Headless Service](JOPLIN_HEADLESS_SERVICE.md).
For Windows autostart, use the
[`install-service-task.ps1`](../../examples/windows/install-service-task.ps1) example.

Example MCP client settings without MCP authorization:

```json
{
  "type": "streamable-http",
  "url": "http://127.0.0.1:8765/mcp"
}
```

Joplin is resolved with the normal connection precedence. `--base-url`,
`--port`, `--token-file`, `--timeout`, and `--allow-remote-api` configure the
upstream Joplin connection. They do not configure the MCP listener.

When GitHub OAuth is enabled, the same listener also serves `/oauth/mcp`.
Both endpoints use one immutable tool registry, validator, executor, service,
and Joplin client factory, and OAuth does not change the `/mcp` endpoint,
headers, or authentication semantics.

`GET /healthz` and `GET /readyz` return only `{"ok": true}` and no credentials
or Joplin data. They are not part of the MCP protocol. A publishing layer
for the whole shared listener may expose them; clients must not treat them as
an authentication check.

## Tools

| Tool | Behavior |
| --- | --- |
| `joplin_list_notebooks` | List active or trashed notebooks and parent relationships; filter by title and count notes |
| `joplin_get_notebook` | Read notebook metadata and trash state |
| `joplin_create_notebook` | Create a root or nested notebook; reject an occupied sibling title |
| `joplin_update_notebook` | Rename, move, or update notebook metadata |
| `joplin_delete_notebook` / `joplin_restore_notebook` | Move to trash or restore; never permanently delete |
| `joplin_list_notebook_notes` | List notes directly contained in a notebook |
| `joplin_list_notes` | List note IDs and core metadata, without bodies |
| `joplin_get_note` | Read Markdown body, tags, notebook, timestamps, todo/source and sharing metadata; optionally only the outline, one section, or a range of characters |
| `joplin_get_notes` | Read up to 20 notes in one call within a shared character budget |
| `joplin_list_note_changes` | List the latest change of each note since a cursor or time: created, updated, trashed, or permanently deleted |
| `joplin_list_note_revisions` / `joplin_get_note_revision` | List the saved versions of a note and read one of them |
| `joplin_delete_note_history` | Permanently delete all saved versions of a note, keeping its current text |
| `joplin_create_note` | Create Markdown/HTML notes with metadata, tags, and base64 attachments; reject an occupied title in the destination notebook |
| `joplin_update_note` | Partially update content/metadata; append, prepend, or replace one passage; replace the tag set or add and remove single tags |
| `joplin_delete_note` / `joplin_restore_note` | Move a note to trash or restore it |
| `joplin_search_notes` | Search by keywords with the normal Joplin search syntax, most relevant first, with a snippet and the matching section |
| `joplin_list_tags` / `joplin_get_tag` | List tags, optionally by title, or read tag metadata |
| `joplin_create_tag` / `joplin_update_tag` | Create a unique normalized title or rename a tag |
| `joplin_delete_tag` | Permanently delete a tag and its note associations |
| `joplin_list_tag_notes` | List notes associated with a tag |
| `joplin_add_tag_to_note` / `joplin_remove_tag_from_note` | Change one tag relation without replacing other tags |
| `joplin_list_resources` / `joplin_get_resource` | List or read attachment metadata, optionally with the text Joplin recognized in the file |
| `joplin_read_image` | Show a PNG, JPEG, GIF, or WebP attachment to the assistant as an image |
| `joplin_read_resource` | Return attachment content as base64, up to 10 MiB decoded |
| `joplin_create_resource` / `joplin_update_resource` | Upload a unique resource identity or replace binary content and metadata |
| `joplin_delete_resource` | Permanently delete an attachment |
| `joplin_list_note_resources` / `joplin_list_resource_notes` | Traverse note-resource relationships in either direction |

Search matches keywords, not meaning, and the tool tells assistants how to
compensate. Every term must appear unless the query starts with `any:1`. A
term matches from the start of a word, so a shortened stem such as `migrat*`
covers other word forms, which matters for inflected languages. Phrases in
quotes, `title:`, `body:`, `tag:`, `notebook:` and `-term` narrow the result.
Assistants are asked to retry with synonyms, stems and the notes' other
languages before reporting that nothing was found.

List and search results accept a bounded `limit` (maximum 100) and a `page`.
While a result has `has_more: true`, request the next page. Note lists also
accept `order_by` and `order_dir`; `updated_time` with `desc` returns recently
changed notes first. `joplin_list_notebooks` and `joplin_list_tags` accept a
`title` in which `*` is a wildcard. Use `joplin_list_notebooks` before
create/move operations to obtain `parent_id`. Tool results contain both JSON
text and MCP `structuredContent`; `joplin_read_image` adds an image block.

### Read long notes

A search result names the `section` that contains the match. Pass that path, or
an exact heading text, as `section` to `joplin_get_note` to read only that
section and its subsections. `outline: true` returns the paths, headings, and
sizes of all sections instead of the body. Path `0` is the text before the
first heading. For a note without headings use `offset` and `max_chars`. When
only a part is returned, `body_range` reports the total length and whether more
text follows. An unknown section returns `SECTION_NOT_FOUND`, and a heading
that occurs more than once returns `SECTION_AMBIGUOUS` with the possible paths.

### Change part of a note

`append`, `prepend`, and `replace_text` change the body without sending all of
it. Added text starts on its own line. `replace_text.find` must occur exactly
once; otherwise the call changes nothing and returns `TEXT_NOT_FOUND` or
`TEXT_AMBIGUOUS`. These edits combine with each other but not with `body` or
`body_html`. The Data API has no conditional writes: the tool reads the body and
immediately writes it back, so do not edit the same note in Joplin at that
moment.

An exact tag title wins; otherwise titles match regardless of case and the
existing tag is reused as it is. A new tag keeps the case it was given.

### Note history

`joplin_list_note_revisions` lists the versions Joplin saved, newest first,
including those of a deleted note. Joplin saves them periodically and removes
old ones according to its note history settings. To restore a version, read it
with `joplin_get_note_revision` and write the text back with
`joplin_update_note`. `REVISION_UNREADABLE` means that the stored chain of
changes is incomplete or still encrypted.

`joplin_delete_note_history` permanently deletes all saved versions, for
example after a password was pasted into a note. Remove the secret from the
current text first, because Joplin saves that text as a new version later. The
deletion reaches every device through sync. The
tool carries `destructiveHint: true` and needs Joplin 3.6 or newer; an older
version returns `JOPLIN_VERSION_UNSUPPORTED` and nothing changes.

### Changes and deletions

`joplin_list_note_changes` reads Joplin's change log, oldest first, for up to
90 days. The log holds only the latest change of each note, so a note created
and then edited is listed as `updated`. Keep the returned `cursor` and pass it later to see only newer
changes, or use `since` to start at a time. `trashed` notes can be restored
with `joplin_restore_note`. For a permanently `deleted` note only the ID
remains; `joplin_list_note_revisions` may still find its saved versions.

### Locked notes

When a note is locked in Joplin, its body and attachment list are not
available: reading or editing them returns `NOTE_LOCKED`. The title, tags,
notebook, and trash state can still be changed. `joplin_get_notes` lists such
IDs under `locked`.

### Images and recognized text

`joplin_read_image` returns images up to 3.75 MB. `joplin_read_resource`
returns the file itself. Joplin Desktop can recognize text in images and PDF
files when that option is enabled there; `include_ocr_text` in
`joplin_get_resource` returns the result, which also reaches a headless Joplin
through sync.

`joplin_create_note` accepts either an existing `parent_id` or a
`notebook_title`. With `notebook_title`, the tool reuses one normalized root
title match or creates that notebook. If neither is supplied, it similarly
finds or creates `MCP Notes`. Multiple matches return
`NOTEBOOK_PATH_AMBIGUOUS`; a matching trashed notebook returns
`NOTEBOOK_NOT_ACTIVE`. Supplying an unknown `parent_id` returns
`NOTEBOOK_NOT_FOUND` and does not attempt the note write.

## Create conflicts

Create tools refuse to create a second object with the same natural identity:

| Object | Compared identity | Error |
| --- | --- | --- |
| Notebook | parent notebook ID and normalized title | `NOTEBOOK_ALREADY_EXISTS` |
| Note | destination notebook ID and normalized title | `NOTE_ALREADY_EXISTS` |
| Tag | normalized title | `TAG_ALREADY_EXISTS` |
| Resource | normalized resource title (`filename` is the default title) | `RESOURCE_ALREADY_EXISTS` |

Name comparison trims surrounding whitespace, uses Unicode NFC, and is
case-insensitive. The check includes notes and notebooks in trash. An error
contains `details.existing_ids`, `details.existing_id` when there is one match,
and `details.recommended_tool`. It is non-retryable and causes no create-side
effect. MCP returns it as an `isError: true` tool result.

Use the returned ID with the corresponding update tool. When a required
replacement cannot be expressed as an update, first rename the old object,
create and verify the replacement at the released path, and only then trash or
delete the renamed object. If an old match is already in trash, restore it long
enough to rename it before creating the replacement.

The note body can be supplied as `body` (Joplin Markdown, which may include
HTML) or `body_html` with an optional `base_url`. Joplin's native
`image_data_url` and `crop_rect` inputs are also exposed. The `attachments`
array accepts `filename`, `mime`, optional title/alt text, and
`content_base64`; each decoded item is limited to 10 MiB. Uploaded images are
appended as `![alt](:/resource-id)` and other files as
`[label](:/resource-id)`.

The HTTP request limit is 16 MiB, including JSON/base64 overhead. Larger files
must be split outside MCP or uploaded by another Joplin client. Resource and
tag deletion are permanent because Joplin does not provide trash endpoints for
those object types; their MCP tools carry `destructiveHint: true`. Note and
notebook deletion remains trash-only and can be reversed with restore tools.

Some Joplin Desktop versions return an empty result for the documented reverse
resource-to-notes endpoint. `joplin_list_resource_notes` falls back to scanning
the exact `:/resource-id` links in note bodies when that happens.

## Availability

The process does not contact Joplin while binding the MCP port. If Joplin is
off, restarting, or temporarily unreachable, each tool call waits for the
bounded `--retry-timeout` (10 seconds by default) and uses retrying reads. A
failure is returned as an MCP tool result rather than terminating the server:

```json
{
  "error": {
    "code": "API_UNAVAILABLE",
    "message": "Joplin API unreachable ...",
    "retryable": true
  }
}
```

Later calls retry and succeed once Joplin returns. Writes perform a retrying
availability preflight but the mutation itself is sent once: automatically
replaying an ambiguous create/update/delete could duplicate or overwrite data.
An ambiguous write returns `AMBIGUOUS_WRITE` with `retryable: false`; inspect
the note before deciding whether to repeat it.

Relevant tuning options:

```text
--timeout SECONDS             timeout for one Joplin HTTP attempt (MCP default 5)
--retry-timeout SECONDS       total bounded availability wait (default 10)
--retry-delay SECONDS         delay between availability attempts (default 1)
--discovery-timeout SECONDS   timeout for each discovery port (default 0.25)
```

## Authorization behavior

MCP bearer authentication is optional and independent of the Joplin token and
OAuth credentials. When configured, the token file is re-read for every request and
clients send `Authorization: Bearer <secret>`. Missing or invalid credentials
return `401`. The file must be a protected, current-user-owned regular file
containing one URL-safe Base64 token that encodes at least 32 bytes;
generate it with `secrets.token_urlsafe(32)`. Symlinks, weak or oversized
tokens, insecure POSIX modes or Windows ACLs, non-ASCII headers, and duplicate
Authorization headers are rejected. Browser-originated requests are also checked against the
allowed Origin set. The [Joplin Headless Service installer](JOPLIN_HEADLESS_SERVICE.md)
generates this token automatically and documents listener binding and
operational commands.
