---
title: "Security rationale and threat model"
description: "Why the security boundaries look the way they do: threat model, trust boundaries, residual risk and the procedure for security-relevant changes."
---

<!-- Copyright (c) 2026 kogeler. SPDX-License-Identifier: MIT. -->

# Security Rationale

Testable security requirements live only in the
[security contract](../contracts/SECURITY.md). Transport-specific boundaries
are in the [agent-interface contract](../contracts/AGENT_INTERFACES.md), and
headless installation guarantees are in the
[service contract](../contracts/SERVICE.md).

## Threat model

The project assumes note bodies, titles, tags, filenames, HTTP requests, and
remote API responses are untrusted. It also assumes a local user may point the
client at the wrong endpoint or expose a listener accidentally. The design
therefore concentrates authority in explicit credential files and explicit
remote-access flags, validates data before side effects, and keeps note content
out of commands and audit records.

The Joplin Data API lacks conditional writes and permanent-delete recovery for
some object types. Concurrency checks and operation metadata make these limits
visible instead of implying stronger backend guarantees. The filesystem side
uses traversal checks, symlink rejection, atomic replacement, backups, and
quarantine to keep local failures inspectable.

## Trust boundaries

- The local CLI trusts its process environment and one explicitly selected
  token source, but never the note content it reads. A token file is trusted
  only after the shared protected reader confirms that no other account can
  read, change, or own it (POSIX mode and owner, or the Windows owner and ACL);
  a token file combined with `JOPLIN_TOKEN` is refused rather than resolved by
  precedence.
- The MCP and OAuth listener authenticates callers independently from the
  private Joplin API credential.
- The reverse proxy terminates public TLS; it does not make the Joplin Data API
  public.
- GitHub workflows receive only the permissions required by their event and
  never provide release credentials to pull-request code.
- Generated documentation is public and must contain no credentials or live
  note data.

## Hosted OAuth clients

OAuth admits Claude and ChatGPT through two exact callbacks; the reasons
behind `SEC-008` are:

- **Callbacks are fixed in code.** Each callback belongs to an assistant's
  own service and only limits where authorization codes may go. Every sign-in
  still needs the owner's consent, the owner's browser for the GitHub login and
  the configured GitHub account. A setting to admit only one assistant would
  add configuration without closing an attack path, so none exists.
- **Each client keeps its own callback.** FastMCP accepts any permitted
  callback for any client, and the MCP SDK redirects request errors before the
  provider runs. The service's client object therefore validates every
  redirect itself, so a client registered for one assistant never sends a code,
  or an error carrying its `state`, to the other.
- **ChatGPT's callback is shared by all its users.** Anyone can create a
  ChatGPT connection to this server and send the owner its sign-in link; the
  Claude callback has the same property. The defences are the consent warning,
  which names the expected credentials address, the binding of consent to the
  browser that completes the GitHub login, and RFC 9207 `iss`, which lets the
  assistant reject a response from a different authorization server.
- **No per-connection callback.** Without issuer identification ChatGPT uses
  `https://chatgpt.com/connector/oauth/{callback_id}`. Accepting it would need
  a prefix pattern, so the service advertises and sends `iss` instead and
  rejects that form with its own audit reason.
- **No client ID metadata documents.** CIMD would make the server fetch
  arbitrary HTTPS documents, add `private_key_jwt` with JWKS retrieval, bypass
  the pending/established registry and its capacity limits, and could move new
  connections to client IDs the allowlist does not know. DCR covers both
  assistants.
- **Renewal while in use.** ChatGPT registers once per connection and does not
  register again when the server forgets the client, so a fixed registration
  lifetime would break a working connection. Every verified exchange renews
  the record, so a registration lasts as long as its grant. A failed renewal
  write is logged and retried on the next use instead of failing a refresh
  whose grant GitHub already rotated. Unused registrations expire with their
  grant, matching GitHub's own six-month refresh-token limit.

## Residual risk

A process running as the same operating-system user can generally read that
user's protected files and Joplin profile. Bearer tokens authorize the holder,
so host compromise or copied credentials remain outside the application's
boundary. Public deployments also depend on correct firewall, TLS proxy, DNS,
and systemd configuration.

## Change procedure

1. Map the change to existing `SEC-*`, `AIF-*`, and `SVC-*` assertions or add a
   new assertion with evidence.
2. Test the failure path and prove that no secret or note content appears in
   stdout, stderr, logs, generated contracts, or service units.
3. Review registry effect metadata for every new destructive operation.
4. Run `make bandit`, the focused integration tests, and `make check`.

Deployment instructions are in
[Self-hosted service](../user/SELF_HOSTED.md) and
[Joplin Headless Service](../user/JOPLIN_HEADLESS_SERVICE.md).
