---
title: "MCP and OAuth interface contract"
description: "Normative MCP and OAuth behavior for Claude and ChatGPT: shared tool registry, transports, authentication, rate limits and resource limits."
---

<!-- Copyright (c) 2026 kogeler. SPDX-License-Identifier: MIT. -->

# Agent Interface Contract

## Assertions

### `AIF-001` - One immutable registry owns every agent operation

**Contract:** Every MCP transport MUST derive tool names, schemas, effects,
and handlers from one ordered immutable registry and invoke handlers through
one validating executor. Every registered tool MUST declare a known read,
write, or destructive effect and use only the supported JSON Schema subset.
HTTP adapters MUST NOT maintain a second operation list or bypass schema
validation and failure classification.

**Evidence:**

- [`test_registry_is_ordered_exact_and_deeply_immutable`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_registry_is_ordered_exact_and_deeply_immutable`
- [`test_registry_rejects_duplicates_bad_effects_and_unsupported_schemas`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_registry_rejects_duplicates_bad_effects_and_unsupported_schemas`
- [`test_registry_builds_every_tool_with_effects_matching_their_names`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_registry_builds_every_tool_with_effects_matching_their_names`
- [`test_effect_is_centralized`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_effect_is_centralized`
- [`test_executor_validates_and_preserves_domain_errors`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_executor_validates_and_preserves_domain_errors`
- [`test_lifecycle_and_transport_contract`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_lifecycle_and_transport_contract`
- [`test_owner_crud_refresh_restart_and_revoke`](../../tests/oauth/e2e/test_oauth_flow.py) - `tests/oauth/e2e/test_oauth_flow.py::test_owner_crud_refresh_restart_and_revoke`

### `AIF-002` - MCP follows its advertised HTTP and stdio lifecycles

**Contract:** `mcp serve` MUST expose MCP Streamable HTTP on loopback `/mcp` by
default. `mcp stdio` MUST exchange one JSON-RPC message per line over
stdin/stdout, write no non-protocol content to stdout, open no MCP, health, or
readiness listener, require no bearer credential for those absent interfaces, and stop cleanly at stdin EOF. Both transports MUST negotiate only supported protocol versions,
implement initialize/initialized, tools/list, and tools/call, and return both
text content and `structuredContent`. The server MUST advertise both transports
through CLI capabilities and MUST NOT require a Markdown workspace.

**Evidence:**

- [`test_lifecycle_and_transport_contract`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_lifecycle_and_transport_contract`
- [`test_lifecycle_tools_live_call_and_protocol_errors`](../../tests/integration/test_mcp_stdio.py) - `tests/integration/test_mcp_stdio.py::McpStdioCliTest::test_lifecycle_tools_live_call_and_protocol_errors`
- [`test_stdio_has_no_http_listener_or_interface_bearer_options`](../../tests/integration/test_mcp_stdio.py) - `tests/integration/test_mcp_stdio.py::McpStdioCliTest::test_stdio_has_no_http_listener_or_interface_bearer_options`
- [`test_serve_remains_the_network_listener_mode`](../../tests/integration/test_mcp_stdio.py) - `tests/integration/test_mcp_stdio.py::McpStdioCliTest::test_serve_remains_the_network_listener_mode`
- [`test_capabilities_advertise_mcp`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpCliSafetyTest::test_capabilities_advertise_mcp`
- [`test_stdio_process_reads_running_joplin`](../../tests_live/test_mcp_stdio_live.py) - `tests_live/test_mcp_stdio_live.py::LiveMcpStdioTest::test_stdio_process_reads_running_joplin`

### `AIF-003` - MCP exposes complete Joplin object workflows

**Contract:** MCP MUST support validated note, notebook, tag, and resource
read/write workflows, relationship traversal, search, trash/restore for notes
and notebooks, and permanent deletion only where Joplin has no trash API.
Binary content MUST enter and leave as bounded base64 data, never a server-side
path. Explicit create operations MUST compare their normalized natural
identity before mutation, including matching trashed objects, and MUST return a
non-retryable `*_ALREADY_EXISTS` error with every existing ID and the matching
update tool rather than create or silently reuse a duplicate. Create preflight
and mutation MUST be serialized within one bridge process.

Every list and search MUST let a client reach all matching objects through
pages of at most 100 items. A partial body edit MUST either apply exactly as
requested or leave the note unchanged, and concurrent partial edits within one
bridge process MUST NOT lose each other's text. An exact tag title MUST win;
otherwise titles MUST match without regard to case, and a new tag MUST keep the
given case. A note version that cannot be rebuilt exactly MUST return an error. Deleting note
history MUST be declared destructive, MUST keep the note itself, and MUST be
refused on a Joplin version whose API would delete the note instead.
Content that Joplin locks MUST return the non-retryable `NOTE_LOCKED` error
rather than an authentication failure.

**Evidence:**

- [`test_note_crud_metadata_tags_and_search`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_note_crud_metadata_tags_and_search`
- [`test_notebook_crud_nesting_notes_trash_and_restore`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_notebook_crud_nesting_notes_trash_and_restore`
- [`test_tag_crud_listing_and_note_relations`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_tag_crud_listing_and_note_relations`
- [`test_resource_crud_content_and_note_relations`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_resource_crud_content_and_note_relations`
- [`test_create_note_from_html_and_with_binary_attachments`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_create_note_from_html_and_with_binary_attachments`
- [`test_create_tools_reject_existing_object_identities`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_create_tools_reject_existing_object_identities`
- [`test_notebook_title_resolves_only_one_root_destination`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_notebook_title_resolves_only_one_root_destination`
- [`test_concurrent_note_create_allows_exactly_one_object`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_concurrent_note_create_allows_exactly_one_object`
- [`test_create_rejects_matching_trashed_note_and_notebook`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_create_rejects_matching_trashed_note_and_notebook`
- [`test_lists_page_through_every_object_and_filter_titles`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_lists_page_through_every_object_and_filter_titles`
- [`test_note_outline_sections_and_batch_reads`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_note_outline_sections_and_batch_reads`
- [`test_partial_note_edits_keep_the_rest_of_the_note`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_partial_note_edits_keep_the_rest_of_the_note`
- [`test_concurrent_appends_do_not_lose_text`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_concurrent_appends_do_not_lose_text`
- [`test_tags_keep_their_case_and_match_without_it`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_tags_keep_their_case_and_match_without_it`
- [`test_history_deletion_is_permanent_and_never_touches_the_note`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_history_deletion_is_permanent_and_never_touches_the_note`
- [`test_note_changes_page_and_tell_trash_from_deletion`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_note_changes_page_and_tell_trash_from_deletion`
- [`test_every_version_matches_the_text_joplin_saved`](../../tests/unit/test_revisions.py) - `tests/unit/test_revisions.py::test_every_version_matches_the_text_joplin_saved`
- [`test_broken_history_is_an_error_instead_of_wrong_text`](../../tests/unit/test_revisions.py) - `tests/unit/test_revisions.py::test_broken_history_is_an_error_instead_of_wrong_text`
- [`test_locked_note_is_reported_without_blocking_its_metadata`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_locked_note_is_reported_without_blocking_its_metadata`
- [`test_images_are_viewable_and_ocr_text_is_readable`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_images_are_viewable_and_ocr_text_is_readable`
- [`test_03_paging_sections_partial_edits_and_images`](../../tests_live/test_mcp_live.py) - `tests_live/test_mcp_live.py::LiveMcpTest::test_03_paging_sections_partial_edits_and_images`
- [`test_02_explicit_creates_reject_existing_natural_identities`](../../tests_live/test_mcp_live.py) - `tests_live/test_mcp_live.py::LiveMcpTest::test_02_explicit_creates_reject_existing_natural_identities`

### `AIF-004` - Invalid operations fail before side effects

**Contract:** Tool definitions and instances MUST pass the supported JSON
Schema subset before handler execution. Unknown objects, invalid content,
unsupported combinations, and Joplin failures MUST return structured stable
domain errors rather than transport crashes or partial writes.

**Evidence:**

- [`test_schema_definition_and_instance_validation`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_schema_definition_and_instance_validation`
- [`test_entity_and_content_validation_errors_are_structured`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_entity_and_content_validation_errors_are_structured`
- [`test_schema_validation_precedes_side_effects`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_schema_validation_precedes_side_effects`

### `AIF-005` - Joplin outages do not terminate the bridge

**Contract:** Binding the agent listener MUST NOT require Joplin availability.
Each call MAY perform a bounded availability wait and retry reads. An outage
MUST return a retryable structured tool error and later calls MUST recover.
Writes MUST be sent once after preflight; ambiguous outcomes MUST be
non-retryable and exposed for operator inspection.

**Evidence:**

- [`test_joplin_outage_is_retryable_tool_error_and_server_recovers`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_joplin_outage_is_retryable_tool_error_and_server_recovers`
- [`test_executor_classifies_expected_failures`](../../tests/unit/test_tool_registry.py) - `tests/unit/test_tool_registry.py::test_executor_classifies_expected_failures`

### `AIF-008` - Public transports enforce bounded resource use

**Contract:** MCP MUST bound request size, decoded resource size, JSON
nesting, active handlers, and stalled connections, and MUST reject an oversized
request or resource before any side effect.

**Evidence:**

- [`test_pre_auth_connection_count_is_bounded`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_pre_auth_connection_count_is_bounded`
- [`test_request_and_decoded_resource_sizes_are_bounded`](../../tests/integration/test_mcp_server.py) - `tests/integration/test_mcp_server.py::McpHttpTest::test_request_and_decoded_resource_sizes_are_bounded`
- [`test_json_nesting_limit_is_independent_of_parser_recursion_behavior`](../../tests/unit/test_json_safety.py) - `tests/unit/test_json_safety.py::test_json_nesting_limit_is_independent_of_parser_recursion_behavior`

### `AIF-009` - Standard GitHub OAuth shares one listener and tool executor

**Contract:** The standard package and native executable MUST include the
GitHub OAuth runtime. `mcp serve --github-oauth` MUST enable
`/oauth/mcp` and OAuth endpoints on the existing listener and port, preserving
legacy MCP authentication. OAuth tools MUST use the common registry,
dispatcher, executor and Joplin service with the same schemas, annotations and
structured results. Concurrent creates across all interfaces MUST retain the
existing duplicate prevention. The OAuth transport MUST remain stateless and
MUST NOT require a second service or listener.

**Evidence:**

- [`test_owner_crud_refresh_restart_and_revoke`](../../tests/oauth/e2e/test_oauth_flow.py) - `tests/oauth/e2e/test_oauth_flow.py::test_owner_crud_refresh_restart_and_revoke`
- [`test_mixed_interface_create_race_and_credential_isolation`](../../tests/oauth/e2e/test_oauth_flow.py) - `tests/oauth/e2e/test_oauth_flow.py::test_mixed_interface_create_race_and_credential_isolation`
- [`test_oauth_metadata_and_challenge_on_one_real_listener`](../../tests/oauth/integration/test_socket_bounds.py) - `tests/oauth/integration/test_socket_bounds.py::test_oauth_metadata_and_challenge_on_one_real_listener`
- [`smoke-standalone`](../../Makefile) - `make smoke-standalone`

### `AIF-010` - OAuth rejection and execution remain bounded

**Contract:** OAuth MUST deny anonymous requests with a protected-resource
metadata challenge. One process MUST bound accepted sockets before headers,
incoming request deadlines, public flow bodies/rate, execution capacity and
state. Authentication and framing rejection MUST precede tool side effects.
Cancelling a request MUST NOT replay a mutation or release its execution slot
before the underlying work finishes. Late worker failures after cancellation
MUST NOT leak private exception details into asyncio logs. Temporary GitHub
identity and token-endpoint failures, including rate limits, MUST
fail closed with `503` and a safe Retry-After while legacy credentials remain
independent. Invalid grants MUST NOT be treated as a temporary GitHub outage.
Each established client MUST have its own token-endpoint budget, so anonymous
token requests or another client cannot block its refresh.

**Evidence:**

- [`test_incomplete_request_deadline`](../../tests/oauth/integration/test_socket_bounds.py) - `tests/oauth/integration/test_socket_bounds.py::test_incomplete_request_deadline`
- [`test_admission_includes_connections_without_headers`](../../tests/oauth/integration/test_socket_bounds.py) - `tests/oauth/integration/test_socket_bounds.py::test_admission_includes_connections_without_headers`
- [`test_ambiguous_http_framing_never_reaches_an_interface`](../../tests/oauth/integration/test_socket_bounds.py) - `tests/oauth/integration/test_socket_bounds.py::test_ambiguous_http_framing_never_reaches_an_interface`
- [`test_request_cancellation_does_not_free_a_running_mutation_slot`](../../tests/oauth/unit/test_execution.py) - `tests/oauth/unit/test_execution.py::test_request_cancellation_does_not_free_a_running_mutation_slot`
- [`test_cancelled_request_retrieves_late_worker_failure_without_logging_private_data`](../../tests/oauth/unit/test_execution.py) - `tests/oauth/unit/test_execution.py::test_cancelled_request_retrieves_late_worker_failure_without_logging_private_data`
- [`test_token_endpoint_outage_does_not_issue_or_replay_tokens`](../../tests/oauth/e2e/test_oauth_security.py) - `tests/oauth/e2e/test_oauth_security.py::test_token_endpoint_outage_does_not_issue_or_replay_tokens`
- [`test_github_outage_fails_closed_without_interrupting_legacy`](../../tests/oauth/e2e/test_oauth_flow.py) - `tests/oauth/e2e/test_oauth_flow.py::test_github_outage_fails_closed_without_interrupting_legacy`
- [`test_anonymous_token_flood_does_not_block_established_refresh`](../../tests/oauth/e2e/test_oauth_security.py) - `tests/oauth/e2e/test_oauth_security.py::test_anonymous_token_flood_does_not_block_established_refresh`
- [`test_established_clients_have_separate_token_budgets`](../../tests/oauth/integration/test_provider_flow.py) - `tests/oauth/integration/test_provider_flow.py::test_established_clients_have_separate_token_budgets`
