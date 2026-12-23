# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and the project adheres to
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.2.0] - 2026-12-23

MCP covers more of the Joplin 3.7 Data API and the reading and editing
features of Joplin's built-in MCP server.

### Added

- Long notes can be read in parts: `joplin_get_note` returns an outline, one
  section, or a range of characters, and `joplin_get_notes` reads up to 20
  notes in one call.
- `joplin_search_notes` returns a snippet for every result and names the
  section that contains the match. Its description covers the to-do, date,
  attachment and source filters.
- `joplin_update_note` can append, prepend, or replace one exact passage
  without sending the whole body, and add or remove single tags.
- `joplin_list_note_revisions` and `joplin_get_note_revision` read the note
  history that Joplin saves.
- `joplin_delete_note_history` permanently deletes the saved versions of a
  note and keeps its current text. It requires Joplin 3.6 or newer.
- `joplin_list_note_changes` lists the latest change of each note since a
  cursor or a point in time, including trashed and permanently deleted notes.
- `joplin_read_image` shows an image attachment to the assistant, and
  `joplin_get_resource` can return the text Joplin recognized in an image or
  PDF.
- Lists and search return pages, so objects beyond the first 100 are
  reachable. Note lists can be sorted, for example by the latest change;
  notebooks and tags can be found by title, and notebooks can report their
  note counts.
- Notes and notebooks report whether they are published or shared, and a
  conflict note names its original.

### Changed

- Tags created through `joplin_create_note` and `joplin_update_note` keep the
  case they were given, as Joplin 3.7 does. An existing tag with exactly the
  given title is preferred; otherwise tags still match regardless of case.
- A note locked in Joplin returns `NOTE_LOCKED` instead of an authentication
  error, and its title, tags, notebook and trash state remain editable.
- Markdown sync keeps a note locked in Joplin as it was last synchronized
  instead of reporting it as deleted.
- Live tests run against Joplin Desktop 3.7.27, and the Terminal acceptance
  test covers the MCP note operations. `make check` and `make ci` also check
  formatting.

## [2.1.0] - 2026-11-29

Hosted ChatGPT now connects to `/oauth/mcp` next to Claude through the same
built-in GitHub OAuth. Upgrading an installation that already uses OAuth is
enough: there is no new option, no state migration and no change to the GitHub
OAuth App or the published routes, and existing Claude connections keep
working.

### Added

- ChatGPT custom MCP servers sign in through `/oauth/mcp` with dynamic client
  registration. The service permits exactly two callbacks,
  `https://claude.ai/api/mcp/auth_callback` and
  `https://chatgpt.com/connector_platform_oauth_redirect`. Each registration
  names one of them and authorizes only with it. `--github-oauth` enables both
  assistants together. ChatGPT's per-connection callbacks and client ID
  metadata documents are rejected.
- `client_registered` audit events name the assistant as `callback=claude` or
  `callback=chatgpt`. A registration with a ChatGPT per-connection callback is
  logged as `registration_rejected reason=chatgpt_connection_callback`.

### Changed

- An OAuth registration in use no longer expires: every sign-in and token
  refresh renews it, so it lasts as long as its grant and Claude no longer
  asks for a new sign-in every six months. A registration unused for about 184
  days expires together with its grant.
- The consent page asks the owner to check that the credentials address
  belongs to the assistant being connected, and the installer asks "Enable
  GitHub OAuth for Claude and ChatGPT?".
- The site, README, package and MCP Registry entry are titled "Joplin MCP for
  Claude & ChatGPT". One connector guide at the existing address covers both
  assistants, and other pages link to it instead of repeating its steps.
- FastMCP 4.2 is the minimum supported version. The runtime accepts
  `py-key-value-aio` 0.5 and `uvicorn` 0.56, and every locked runtime,
  development, documentation and build dependency, the pinned uv and the
  CodeQL action are updated to their current releases. Existing OAuth state
  keeps its format and needs no migration.
- A pull request's vulnerability audit fails only on advisories the change
  introduces; advisories already in its base are reported as warnings. A
  Dependabot update is therefore no longer blocked by an advisory in an
  unrelated package. Pushes to `main` and releases still audit the complete
  graph strictly, and an exact reviewed exception list replaces the
  all-or-nothing result. Dependabot also waits a week before proposing a new
  GitHub Actions release.
- The workflow that copies `CHANGELOG.md` into pull-request descriptions runs
  on `pull_request` instead of `pull_request_target`, which GitHub blocks in
  public repositories. It writes only for branches of this repository; a pull
  request from a fork keeps its description unchanged.

## [2.0.0] - 2026-11-28

This major release removes the ChatGPT Custom GPT Actions interface. OpenAI
retires Custom GPTs, and their actions with them, on 2026-12-11 for standard
ChatGPT plans. Hosted Claude, MCP clients and the Markdown workflow are
unchanged; ChatGPT has no supported interface in this release.

### Removed

- The ChatGPT Actions interface: the `/api/gpt/v1/*` routes, which now return
  `404`, the `gpt-actions export-openapi` command, the `mcp serve` and
  `mcp oauth-check` options `--gpt-actions`, `--gpt-actions-token-file`,
  `--gpt-actions-max-request-bytes`, `--gpt-actions-max-response-chars`,
  `--gpt-actions-max-concurrency` and `--gpt-actions-rate-limit`, the
  `gpt_actions_optional_transport` and `gpt_actions_openapi_export`
  capability flags, the `scripts/prepare_chatgpt_action.py` setup assistant,
  the `-GptActionsTokenFile` parameter of
  `examples/windows/install-service-task.ps1`, the ChatGPT Actions guide and
  its contract assertions, whose IDs `AIF-006`, `AIF-007` and `SEC-006` stay
  retired.
- The headless installer no longer generates an Actions bearer token, passes
  Actions options to the service unit or smoke-tests the Actions route. Once
  the restarted services pass their checks it deletes the retired
  `~/.config/joplin-md-sync/gpt-actions-token`; `--clean` removes it as well.

### Changed

- The site, README, package and MCP Registry entry are now titled "Joplin MCP
  for Claude" and no longer advertise ChatGPT.
- The installer's MCP smoke test also requires that a request without the
  bearer token is rejected.
- The OAuth runtime accepts FastMCP 4.2.

### Migration from 1.x

- Remove every `--gpt-actions*` option from your own `mcp serve` and
  `mcp oauth-check` command lines, service units and scheduled tasks. Version
  2.0.0 rejects them as unknown arguments, so a unit that still passes them
  does not start. Rerun the updated `examples/windows/install-service-task.ps1`
  to re-register a Windows task.
- Upgrade a headless installation with the current installer from `main`, for
  example the quick-runbook command with `--upgrade`. It rewrites the adapter
  unit without the Actions options before it replaces the executable, and it
  refuses to keep a 1.x executable behind that unit, including a saved
  `--joplin-md-sync-version` pin; pass `--joplin-md-sync-version latest`.
- Do not upgrade to 2.0.0 with an installer from 1.x, such as a saved copy.
  It still writes the Actions options: with GitHub OAuth enabled its
  preflight check fails and 1.x keeps running; without OAuth it installs
  2.0.0, the adapter does not start and both services stay stopped. Rerun the
  current installer with `--upgrade` to recover.
- To keep a Custom GPT working until OpenAI retires it, stay on 1.8.1: run the
  installer from tag `v1.8.1` with `--installer-ref v1.8.1
  --joplin-md-sync-version 1.8.1` and keep its
  [Actions guide](https://github.com/kogeler/joplin-md-sync/blob/v1.8.1/docs/user/CHATGPT_ACTIONS.md).
- After upgrading, delete the Custom GPT or its action, remove the public
  `/api/gpt/v1/*` route from your reverse proxy or tunnel and delete any
  Actions token file you created yourself. A 1.x adapter unit restored from an
  upgrade backup still passes `--gpt-actions*` options; remove them before
  starting it.

## [1.8.1] - 2026-11-15

### Added

- Each release is published to the official MCP Registry as
  `io.github.kogeler/joplin-md-sync`, so MCP clients and directories can find
  and install it from PyPI with `uvx`.

### Changed

- The README, package description and site lead with what sets the project
  apart: OAuth for hosted Claude built into the server with no separate OAuth
  proxy, ChatGPT through Custom GPT Actions until OpenAI retires them on
  2026-12-11, and one installer for the whole headless stack. The home page
  and interface guide compare it with Joplin Desktop's built-in MCP server.
- The note search tool now tells assistants that it matches keywords rather
  than meaning and how to compensate: `any:1` for alternatives, shortened word
  stems for other word forms, and retries with synonyms and other languages
  before reporting that nothing was found.
- The documentation site is renamed "Joplin MCP for Claude & ChatGPT" and puts
  the Claude connector first. Every page has its own search title and
  description, link previews, and a sitemap date from its last change; the home
  page carries structured data. `robots.txt` welcomes search, assistant and
  training crawlers, `llms.txt` lists every page, and each publication notifies
  IndexNow search engines about changed pages.

## [1.8.0] - 2026-11-05

### Added

- GitHub OAuth for hosted Claude. Every standard installation and native
  executable includes the OAuth runtime; `mcp serve --github-oauth` enables
  GitHub login for one configured numeric account ID on the existing HTTP port
  at the client-neutral `/oauth/mcp` route, which currently accepts only hosted
  Claude. Configure it with CLI flags or protected secret files, look up the
  account ID, check it with `mcp oauth-check` and revoke grants with
  `mcp oauth-reset`; grants are stored encrypted, and the installer manages
  OAuth on the existing service unit.
- OAuth protection: anonymous client registrations stay pending until the
  owner signs in, registration, token and browser flows and each connected
  client have separate rate budgets, the consent screen warns to approve only a
  connection the owner started, and credential-free `oauth_audit` log lines
  record security events at default verbosity.
- Nginx examples for the existing HTTPS hostname that keep OAuth callback codes
  out of request logs.
- Pull request candidates: CI publishes every push of a pull request that
  changes `.version` as a prerelease `vX.Y.Z-prN.gSHORTSHA` with smoke-tested
  Linux executables, installable with the normal installer. Only the newest
  candidate per pull request is kept, and releasing a version removes its
  candidates.
- OAuth acceptance: process and TLS end-to-end tests for login, every tool,
  identity and grant rejection, refresh, restart and limits, tracked by exact
  case ID, plus a GitHub TLS client probe in every distribution and separate
  checks against the real Joplin Data API and systemd sandbox.

### Changed

- The headless installer works without setup flags: it asks for missing
  values, hides secrets and keeps configured settings on updates. `--reconfigure`
  starts a fresh setup and `--clean` removes the installation without prompts.
  Sync credentials are reused only for a matching account or bucket, a changed
  adapter is verified before services stop, and a failed Joplin install is
  rolled back. The installer is split into modules, and `--installer-ref`
  selects its branch, tag or commit.
- The headless-service guide is now the task-oriented Joplin Headless Service
  runbook `JOPLIN_HEADLESS_SERVICE.md`, with its examples tested against the
  installer.
- Runtime requirements are bounded to tested minor or major versions, so PyPI
  installs never resolve untested releases; Dependabot raises a bound when a
  release falls outside it.
- Development uses uv dependency groups with one universal `uv.lock`, and Make
  installs a hash-pinned uv itself. Workflows keep only GitHub-specific steps
  and call Make targets for everything else. Pull requests are gated by one
  `CI result` check and the ruleset's CodeQL code scanning rule.
- Agents need explicit authorization for commits and pushes and write all
  project material in English.

## [1.7.1] - 2026-10-20

### Changed

- Require agents to leave PR descriptions to CI and update `CHANGELOG.md`
  instead of manually writing or editing PR bodies, including at creation.
- Maintain the complete Python dependency graph through one daily Dependabot
  version-update group, including transitive packages across all four audience
  locks. Keep one open version-update PR per ecosystem, automatically rebase
  bot branches, and explicitly group security updates separately for Python
  and GitHub Actions.
- Run offline acceptance with an immutable upstream Dependabot pip updater in
  Linux CI. Exercise real direct and shared transitive updates, security
  grouping, repeatability, hash-verified installation, and incompatible graphs
  using synthetic wheels; keep CI as a validator rather than another writer
  of bot branches.

### Security

- Pass Terminal settings, including sync passwords and S3 keys, through
  Joplin's stdin JSON import instead of child process arguments. Support a
  protected access-key/username file for unattended S3 setup; keep hidden
  interactive prompts for both S3 keys as the default, with files optional.
- Regenerate all four dependency locks through the normal whole-graph refresh,
  removing vulnerable transitive versions that blocked otherwise unrelated
  Dependabot pull requests.

### Fixed

- Preserve custom headless-service ports, paths, remote-MCP policy and filesystem
  sandbox exceptions during upgrades; deploy current supervisor helpers and both
  units, retain prior executable/service files, and stop both services on failure.
- Reject failed or incomplete initial sync reports even when Joplin exits zero.
  Add real Terminal installation and signed S3 upload/download acceptance to CI,
  and document custom S3-compatible providers and safe sync-target replacement
  boundaries.
- Publish the GitHub Release before PyPI, whose file names can never be reused,
  and skip PyPI when it already holds the version. A release interrupted before
  or during GitHub publication, for example because a workflow change reached
  `main` meanwhile, now leaves nothing public and is retried from the next
  `main` commit; an unpublished draft from the failed attempt is replaced.

## [1.7.0] - 2026-09-24

### Added

- Let `mcp stdio` read its Joplin token from a protected `--token-file PATH`
  or from `JOPLIN_TOKEN`, so IDE configurations no longer have to place the
  token in the process argument vector. `capabilities` advertises this as
  `mcp_stdio_token_file`.

### Changed

- Take the Joplin token from exactly one source in every command:
  `--token-file` and a non-empty `JOPLIN_TOKEN` together now fail with an
  error naming both sources instead of the file silently winning, and an empty
  `JOPLIN_TOKEN` counts as unset. For `mcp stdio` the compatibility `--token`
  is mutually exclusive with `--token-file` and follows the same rule; existing
  `--token` configurations keep working. To migrate, unset `JOPLIN_TOKEN`
  wherever a command also receives `--token-file`.
- Keep CI version increment and release consistency enforcement blocking while
  removing duplicated concrete version, action, and checksum literals from
  test expectations.
- Move every exact direct tool pin into four native `requirements-*.in`
  pip-compile inputs so Dependabot updates each input together with its
  generated hash lock, exclude `pyproject.toml` from Dependabot's pip
  manifests, and keep the local resolver on Dependabot's pip and pip-tools
  pair.
- Make `make freeze-check` recompile each input constrained by its committed
  lock, so newer upstream releases no longer fail CI as lock drift.
- Let ordinary pull requests keep an already published `.version` and
  accumulate notes under `Unreleased`. A changed or still unpublished version
  must continue to advance.
- Refresh the managed pull-request description only when `CHANGELOG.md`
  changes, and grant pull-request write only to that job.
- Treat a complete existing release as a no-op for later `main` pushes even
  after `main` has moved past its tag, and refuse to publish a later commit
  under a version whose GitHub Release is already published.
- Keep all Make environments under `.venvs/<key>/`, keyed by a hash of the OS
  machine ID and local user, so one checkout on a shared or network drive works
  from several machines. `make clean` removes only the current host's
  environments.

### Removed

- Stop publishing the internal `dev`, `test`, `package`, and `docs` extras in
  package metadata; those tool sets are repository-only locks.

### Security

- Read every Joplin token file, for all commands, with the same protected
  reader as the MCP and GPT Actions bearer files: a bounded single-line regular
  file opened without following symlinks and owned by the current user with no
  group or other access on POSIX. Rejections never echo the file content, and
  tokens from the file or environment are redacted like `--token`. To migrate,
  run `chmod 600` on an existing Joplin token file.
- Enforce Windows ACLs for Joplin, MCP, and GPT Actions token files: the owner
  must be the current user, SYSTEM, or Administrators, and no other account may
  read, change, or re-permission the file. To migrate, restrict each token file
  with `icacls FILE /inheritance:r /grant:r "%USERNAME%:(R)"`.
- Recommend `--token-file` in every stdio configuration example; `--token`
  exposes the token to the process list and to agents that receive the
  editor's MCP configuration.

### Fixed

- Redact registered tokens from logged exception tracebacks and stack traces
  on stderr and in `--log-file`, not only from log messages.

## [1.6.0] - 2026-08-22

### Added

- Add a local MCP stdio transport for IDEs and agents that launch the native
  executable directly, with a required Joplin `--token` and a Joplin `--port`
  that defaults to `41184`.
- Add isolated transport coverage and read-only live acceptance against both
  the source CLI and the native one-file executable.
- Run the MCP, GPT Actions, and stdio live suite in CI against a
  checksum-verified official Joplin Desktop 3.6.15 Linux binary with all state
  isolated under a temporary directory.

### Changed

- Advertise local stdio alongside the existing Streamable HTTP MCP transport
  throughout CLI capabilities, package documentation, and the public site.
- Replace live-test access to a user's running Joplin and repository token with
  an ephemeral profile that Python starts, stops, and removes for every test
  session.

### Security

- Keep stdio stdout exclusive to newline-delimited JSON-RPC, bound individual
  messages, and stop cleanly when the client closes stdin.
- Keep `mcp serve` as the network listener mode while ensuring `mcp stdio`
  opens no MCP, GPT Actions, health, or readiness ports and accepts no bearer
  credential for those disabled interfaces.

## [1.5.6] - 2026-08-21

### Changed

- Reframe the GitHub and PyPI project page around direct ChatGPT Actions, MCP,
  and automated headless Joplin deployment, with Markdown synchronization
  presented as the review-oriented secondary interface.
- Rebuild the documentation homepage, navigation, product overview, interface
  chooser, and self-hosted guide around the same ChatGPT/MCP-first workflow.
- Add a concise end-to-end headless example that installs Joplin Terminal and
  the combined agent service, publishes only the guarded interface, and
  prepares a private Custom GPT.
- Update package summary and search keywords to describe ChatGPT, MCP, and
  self-hosted use cases on PyPI.

### Fixed

- Keep the complete product name and a hint of the next section visible in the
  mobile homepage viewport while preserving the Joplin data-flow visual.

## [1.5.5] - 2026-08-21

### Added

- Publish the verified wheel and source distribution to PyPI through Trusted
  Publishing with provenance attestations, enabling versioned `pip` and
  `pipx` installation directly from `joplin-md-sync`.

### Changed

- Build Python distributions once after the complete release gate and reuse
  the same workflow artifact for PyPI and GitHub Releases.
- Normalize source-distribution ownership and timestamps from the release
  commit so recovery builds retain the original published SHA-256 digest.
- Track PyPI and GitHub publication independently so a partially completed
  release can resume without replacing an existing package, tag, or asset.

### Security

- Isolate PyPI publication in the protected `pypi` GitHub Environment with
  only job-scoped OIDC permission and no stored PyPI credential.

## [1.5.4] - 2026-08-21

### Added

- Add a test-backed contract catalog with stable requirement IDs and exact
  pytest or unittest evidence links for CLI, workspace, synchronization, agent
  interfaces, service, security, dependencies, CI, and releases.
- Add reproducible generated-site and Chromium screenshot audits for routes,
  links, anchors, canonical metadata, assets, and responsive rendering.

### Changed

- Reject duplicate note, notebook, tag, and resource identities in the shared
  MCP and GPT Actions service, returning the existing IDs and appropriate
  update tool instead of silently creating or reusing another object.
- Replace the complete CI/CD pipeline with reusable, least-privilege quality,
  compatibility, distribution, dependency-review, CodeQL, version, Pages,
  dependency-submission, PR-body, and idempotent release workflows.
- Replace environment-specific `pip freeze` output with four reproducible,
  purpose-specific `pip-compile` locks whose artifacts are all verified by
  SHA-256. Direct dependencies remain on their latest stable releases while
  Windows jobs install only the cross-platform test or package tools they need.
- Separate public documentation into user, contract, maintenance, and
  site-input sections, and publish the complete structure through MkDocs,
  `llms.txt`, and the canonical-domain sitemap.

### Security

- Pin every external GitHub Action to a reviewed commit SHA, submit exact
  direct and transitive Python dependencies to GitHub's dependency graph, and
  enforce Bandit, dependency audit, actionlint, and CodeQL gates.

### Fixed

- Make the test and package locks installable on Windows by explicitly pinning
  their shared platform dependency and checking Windows 3.13 and 3.14 wheel
  resolution from the complete Linux CI contract.
- Omit Google Analytics configuration when the Pages variable exists but has
  no value, keeping strict documentation builds valid before analytics setup.
- Keep the Linux-only service installer parser audit out of Windows package
  tests and assign all repository paths to the project code owner.
- Upload release assets through GitHub's dedicated uploads endpoint and verify
  every response before publishing the draft release.

## [1.5.3] - 2026-07-29

### Added

- Add a responsive MkDocs Material documentation site with a product-focused
  homepage, agent workflow and self-hosting guides, an agent-readable
  `llms.txt`, and GitHub Pages deployment for
  `joplin-mcp.romancello.net`.

## [1.5.2] - 2026-07-28

### Fixed

- Make the ChatGPT Actions setup assistant use the observed ChatGPT Action
  User-Agent and request profile, probe note search and related read paths, and
  report recognized Cloudflare edge blocks.

## [1.5.1] - 2026-07-27

### Changed

- Mark every generated ChatGPT Action as non-consequential so users can select
  **Always allow** for reads, writes, and destructive operations.

## [1.5.0] - 2026-07-22

### Added

- Support every sync target exposed by Joplin Terminal 3.6.2 in the headless
  service installer: filesystem, OneDrive, Nextcloud, WebDAV, Dropbox, S3,
  Joplin Server, Joplin Cloud, and Joplin Server SAML.
- Add native interactive browser authentication for OneDrive, Dropbox, and
  Joplin Cloud plus a validated SAML browser/code exchange.

### Changed

- Replace the Nextcloud-specific installer interface with a target-neutral
  sync configuration and protected credential-file inputs for automation.
- Document every installer option, accepted value, default, environment
  override, mode interaction, and lifecycle effect in one CLI reference.
- Bootstrap existing E2EE keys only when the synchronized data uses E2EE, so
  unencrypted and new sync targets install without a false failure.

### Security

- Refuse symlinked, non-regular, foreign-owned, group-readable, world-readable,
  multiline, and oversized sync or E2EE secret files.

## [1.4.1] - 2026-07-21

### Changed

- Consolidate endpoint validation, OpenAPI export, paste-ready GPT
  Instructions, editor configuration, Preview acceptance, and troubleshooting
  into one ChatGPT Actions runbook.
- Replace manual endpoint commands with one interactive assistant that asks
  only for the public host and Actions token, verifies the remote boundary, and
  writes the generated Git-ignored OpenAPI contract.
- Document copy-ready values for every field in the GPT Configure screen and
  the separate API key/Bearer credential step in the Action editor.

## [1.4.0] - 2026-07-21

### Added

- Add a copyable agent-notes repository template with a guarded Markdown sync
  runbook and verified latest standalone installer.

### Changed

- Make the headless installer generate separate Actions and MCP bearer tokens,
  always enable MCP authentication, and report only the protected token-file
  paths after successful installation.

### Fixed

- Validate generated and preserved Actions tokens using the same minimum
  decoded 32-byte length as the running service.
- Harden MCP and Actions authentication against weak or unsafe token files,
  non-ASCII and duplicated Authorization headers, malformed URL targets,
  deeply nested JSON, and unbounded pre-authentication connection threads.

## [1.3.0] - 2026-07-20

### Added

- Optional authenticated ChatGPT Custom GPT Actions routes in the existing MCP
  listener, backed by the same tool registry, JSON Schema validator, executor,
  Joplin service, and client factory.
- Deterministic on-demand OpenAPI 3.1 export, dedicated
  rotatable token-file authentication, request/response limits, bounded
  concurrency, rate limiting, health endpoints, and redacted audit metadata.
- Separate service deployment and Custom GPT editor guides, paste-ready GPT
  instructions, and a unified systemd installer.
- Opt-in real-Joplin GPT Actions acceptance coverage for every exposed tool,
  credential isolation and rotation, transport and validation failures, limits,
  unavailable upstreams, and failure-safe cleanup of randomized test content.

### Changed

- Consolidate MCP and Actions deployment into one `joplin-md-sync.service`,
  with a mandatory separate Actions token and optional MCP bearer token, and
  consolidate service installation and operations into `docs/SERVICE.md`.
- Name the combined adapter release selector `--joplin-md-sync-version` and
  include the complete headless service installer in source distributions.

### Fixed

- Validate notebook icons as JSON-serialized Joplin `FolderIcon` objects before
  any create or update request, preventing malformed icon strings from crashing
  the Joplin Desktop sidebar.

## [1.2.0] - 2026-07-18

### Added

- Foreground MCP Streamable HTTP server (`mcp serve`) with tools for notebook
  and note listing, full note/metadata reads, create/update/tag/trash actions,
  and Joplin full-text search.
- Complete MCP CRUD for nested notebooks and tags, note/notebook restore,
  entity relationship traversal, and explicit permanent-delete annotations for
  tags and resources.
- HTML note creation plus binary resource list/read/upload/update/delete and
  one-call note creation with bounded base64 attachments and generated Joplin
  `:/resource-id` links.
- Resilient Joplin availability handling for MCP: lazy startup, bounded retry
  waits, structured retryable tool errors, and recovery without daemon restart.
- Optional independent MCP bearer authorization with token-file rotation,
  loopback/Origin protections, a systemd user unit, and a Windows Task
  Scheduler installer.
- Opt-in `make test-live` acceptance suite against a real local Joplin profile.
  It uses randomized object names, refuses to update/delete non-owned note IDs,
  verifies pre-existing note state, and cleans up only its own objects.

## [1.1.0] - 2026-07-18

### Added

- Native one-file executables for Linux AMD64, Linux ARM64, and Windows AMD64.
  Each executable is built and smoke-tested on its target GitHub Actions runner
  before inclusion in the release and the shared `SHA256SUMS.txt` inventory.

## [1.0.0] - 2026-07-17

### Added

- Two-way synchronization (`pull`, `push`, `sync`) between the local Joplin
  Data API and a Markdown workspace with true three-way (base/local/remote)
  classification.
- Managed Markdown format: one-line JSON metadata header (id, schema, tags,
  title); notebooks as directories with `.joplin-folder.json`.
- SQLite state database with full base snapshots, tombstones, conflict
  records, and an operation journal with crash recovery (`recover`).
- Optimistic concurrency: pre-write revalidation of both sides, post-write
  verification, per-note abort on concurrent modification (exit code 5).
- Conservative deletion policy: reported by default, applied only with
  `--propagate-deletes` (local quarantine / Joplin trash, never permanent).
- Conflict bundles (`base.md`, `local.md`, `remote.md`, `metadata.json`)
  with staleness-checked `resolve --take-local | --take-remote |
  --merged-file` and `discard`.
- Non-mutating `diff` with `--summary`, `--name-status`, `--unified`,
  `--three-way`, `--against`, `--note`, `--exit-code`, `--offline`.
- Agent contract: deterministic `--json` envelopes on stdout, logs on
  stderr, stable exit codes 0–9, `capabilities`, `agent-manifest.json`.
- `doctor`, `status`, `note set-title/set-tags/validate`,
  `resources pull`, `update-check` (GitHub releases), port discovery
  (41184–41194), token redaction everywhere.
- Packaging: wheel, sdist, standalone `.pyz` zipapp; `scripts/bootstrap.py`;
  CI and release workflows for Windows and Linux.
- Built-in default endpoint `http://127.0.0.1:41184`: only `JOPLIN_TOKEN`
  needs to be configured; port discovery (41184–41194) remains as fallback
  and CLI/env/workspace settings override it.

### Changed

- Project tooling reworked around a Makefile (`make help`): two separate
  local virtual environments — `venv/` (runtime, package installed
  editable) and `venv-dev/` (ruff/mypy/pytest/build) — with dev tools
  declared in `[dependency-groups]` and pinned via a full `pip freeze` lock in
  `requirements-dev.txt` (`make freeze`). CI and the release workflow reuse
  the same Makefile targets.
- The version's single source moved to the root `.version` file:
  `pyproject.toml` reads it dynamically and `__version__` is resolved at
  runtime (zipapp embeds a copy; wheels use distribution metadata).
- Tests run in four isolated pytest-xdist workers by default; set
  `TEST_WORKERS=N` to override the Makefile default.
- CI runs the built `.pyz` explicitly on every Windows/Linux and Python
  matrix entry. Wheel and zipapp smoke tests no longer rebuild artifacts.
- Merges to `main` create an annotated `vX.Y.Z` tag from `.version` and
  publish the corresponding GitHub release. Pull requests require a strict
  version increment relative to their base commit.

### Fixed

- CLI log handlers and failed SQLite connections are closed deterministically,
  preventing `WinError 32` failures during temporary-directory cleanup.
- Restoring a trashed note during conflict resolution now uses
  `PUT deleted_time=0` — real Joplin rejects `POST /notes` with an existing
  id (UNIQUE constraint). Recreation via POST is kept for permanently
  deleted notes.
- `resources pull` no longer misreports Joplin note-to-note links
  (same `:/id` syntax) as missing resources.
- The fake Joplin test server was aligned with observed real-Joplin
  behavior: POST with an existing id fails, single-note GET returns trashed
  notes, PUT applies to trashed notes.
