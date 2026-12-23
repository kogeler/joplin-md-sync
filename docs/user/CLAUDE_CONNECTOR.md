---
title: "Connect Claude and ChatGPT to Joplin with GitHub login"
description: "Connect hosted Claude and ChatGPT to your Joplin notes with built-in GitHub OAuth: OAuth App, service setup, HTTPS routes, checks and recovery."
---

# Connect Claude and ChatGPT

Hosted Claude and ChatGPT connect to `https://EXISTING_HOST/oauth/mcp` and sign
in with one GitHub account that you configure. OAuth is built into the standard
package and native executable, so no separate OAuth proxy or identity gateway
is needed. `--github-oauth` enables it on the existing MCP service and port for
both assistants at once; nothing is configured per assistant.

## Scope and limitations

- **Hosted Claude and ChatGPT only.** Each client registration names exactly
  one of two callbacks: `https://claude.ai/api/mcp/auth_callback` for Claude
  custom connectors, or `https://chatgpt.com/connector_platform_oauth_redirect`
  for ChatGPT custom MCP servers. Every other redirect is rejected, including
  the loopback redirects of Claude Code and other local clients, which keep
  using `/mcp` with its Bearer token.
- **One GitHub.com account.** Access is bound to one numeric GitHub user ID.
  GitHub Enterprise Server and organization or team rules are not supported.
- **Public HTTPS.** Both assistants connect from the internet, so the OAuth
  routes need a public HTTPS origin through a reverse proxy or tunnel. The
  listener itself can stay on loopback.
- **Separate credentials.** `/mcp` keeps its own Bearer token and does not
  accept OAuth tokens; `/oauth/mcp` accepts only OAuth tokens. OAuth requires a
  protected `/mcp` Bearer token, even on loopback. Joplin's Data API stays
  local.
- **Full tool access.** The account can use every registered MCP tool; there
  are no read-only scopes. Note deletion moves notes to trash; tag,
  resource, and note history deletion is permanent. Saved versions are
  readable too, including those of deleted notes, until their history is
  deleted. The assistant may restrict tools further, as
  ChatGPT does by plan.
- **GitHub dependency.** Every request rechecks the GitHub identity, so a
  GitHub outage or revoked grant blocks OAuth access.

## Create the GitHub OAuth App

Register a GitHub.com OAuth App under **Settings > Developer settings > OAuth
Apps**:

| Field | Value |
| --- | --- |
| Homepage URL | `https://EXISTING_HOST` |
| Redirect URI (authorization callback URL) | Exactly `https://EXISTING_HOST/auth/callback` |
| Allow wildcard matching | Off |
| Enable Device Flow | Off |
| Expire user access tokens | On; older forms show it under **Optional features** |

The service requests only `read:user`, no repository permissions, and requires
expiring access and refresh tokens. Generate a Client Secret; it stays on your
server and is never entered in an assistant. See
[GitHub OAuth authorization](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps).

Resolve the numeric ID of the account that may sign in:

```bash
joplin-md-sync mcp github-user-id --login YOUR_LOGIN --json
```

Save the returned `github_user_id`. Access depends on that ID, not on the
username, so renaming the account does not transfer access to whoever takes
its former name. If the lookup is unavailable, supply an independently verified
numeric ID.

## Enable OAuth on the service

### With the headless installer

Pass `--github-oauth` to the [installer](JOPLIN_HEADLESS_SERVICE.md); a new
installation also offers it as a question. The installer asks only for missing
values (public origin, Client ID, hidden Client Secret and numeric user ID),
creates private secret and signing-key files, and checks the new executable and
configuration before it restarts a healthy service. Settings flags answer
individual questions for automation.

Upgrades read the OAuth settings back from the installed unit and keep them.
`--no-github-oauth` removes OAuth from the unit but keeps settings and grants;
`--github-oauth` enables it again. Purge removes the installer-created OAuth
state, settings and secret files; custom state directories and operator-owned
files stay.

The Linux user unit sets `PrivateUsers=true`, so the host must allow
unprivileged user namespaces; see
[systemd sandbox requirements](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#PrivateUsers=).
On Ubuntu hosts that restrict them through AppArmor, also allow `userns` for
`/usr/lib/systemd/systemd-executor` as described in the
[Ubuntu namespace policy](https://documentation.ubuntu.com/release-notes/24.04/#unprivileged-user-namespace-restrictions).
An error at `CAPABILITIES` before application startup usually means this host
policy; correct the policy instead of disabling the sandbox.

### Manually

Create the private files in a directory outside any Markdown workspace. This
script reads the Client Secret through a hidden prompt and generates a separate
signing key. Neither secret is printed or placed in process arguments, and
existing files are preserved:

```bash
python3 - <<'PY'
import base64
import getpass
import os
import secrets
from pathlib import Path

os.umask(0o077)
config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'joplin-md-sync'
config.mkdir(mode=0o700, parents=True, exist_ok=True)
secret_path = config / 'github-client-secret'
key_path = config / 'oauth-signing-key'
if secret_path.exists() or key_path.exists():
    raise SystemExit('Secret files already exist; preserve them or select a new private directory.')
secret = getpass.getpass('GitHub OAuth App Client Secret: ')
with secret_path.open('x', encoding='ascii') as output:
    output.write(secret + '\n')
with key_path.open('x', encoding='ascii') as output:
    output.write(base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b'=').decode() + '\n')
PY
```

All other settings are explicit CLI values, as in the
[example arguments](../../examples/oauth/github-oauth-args.sh):

```bash
OAUTH_ARGS=(
  --github-oauth
  --github-oauth-public-url https://EXISTING_HOST
  --github-oauth-client-id YOUR_GITHUB_OAUTH_APP_CLIENT_ID
  --github-oauth-client-secret-file /home/USER/.config/joplin-md-sync/github-client-secret
  --github-oauth-signing-key-file /home/USER/.config/joplin-md-sync/oauth-signing-key
  --github-oauth-allowed-user-id 12345678
  --github-oauth-login-hint YOUR_LOGIN
  --github-oauth-state-dir /home/USER/.local/state/joplin-md-sync/oauth
  --github-oauth-access-token-ttl 3600
)
```

The login hint is optional and grants nothing. The access-token lifetime is
600 to 3600 seconds. Missing flags, relative paths, unsafe permissions and
ambiguous routes fail before binding. Use `0600` files and `0700` directories
on Linux, owner-only ACLs on Windows; see the
[CLI reference](CLI.md#github-oauth-on-the-existing-mcp-listener).

Validate with the connection and Bearer options of your service, then start it
on the same port as before:

```bash
joplin-md-sync mcp oauth-check "${OAUTH_ARGS[@]}" \
  --token-file /protected/joplin-token --auth-token-file /protected/mcp-token --json
joplin-md-sync mcp serve "${OAUTH_ARGS[@]}" \
  --token-file /protected/joplin-token --auth-token-file /protected/mcp-token
```

`oauth-check` makes no GitHub calls, opens no listener and creates no state.
Native executables and wheel or source installations include the OAuth
runtime; a zipapp needs an environment with the standard package dependencies.

## Publish the OAuth routes

Keep the current `/mcp` proxy rules and send these routes to the same adapter
listener. For Nginx, inside the existing HTTPS server
([example file](../../examples/oauth/nginx-routes.conf)):

```nginx
location = /healthz { return 404; }
location = /readyz { return 404; }

location ~ ^/(oauth/mcp|authorize|register|token|consent|auth/callback|\.well-known/oauth-authorization-server|\.well-known/oauth-protected-resource(/oauth/mcp)?)$ {
    access_log off;
    error_log /dev/null crit;
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $http_host;
    proxy_http_version 1.1;
    proxy_buffering off;
    client_max_body_size 16m;
}
```

- Use your adapter port if it is not `8765`. The service builds discovery
  documents and callbacks from the configured public origin, not from
  forwarded headers. Pass the documents through unchanged.
- Keep `/healthz` and `/readyz` private. A tunnel that forwards the whole
  hostname, such as Cloudflare Tunnel, must block them itself; for a local
  `cloudflared` configuration, put this rule before the hostname's main rule:

  ```yaml
  - hostname: EXISTING_HOST
    path: ^/(healthz|readyz)$
    service: http_status:404
  ```

- Callback URLs carry codes and state, so the example disables raw access and
  error logs for these routes. If you audit the proxy, record only method,
  normalized path and status, and apply the same rule to any outer proxy or
  CDN.

Check the public routes from any machine:

```bash
origin=https://EXISTING_HOST
for path in /.well-known/oauth-protected-resource/oauth/mcp \
  /.well-known/oauth-authorization-server /healthz /readyz; do
  echo "$(curl -s -o /dev/null -w '%{http_code}' "$origin$path") $path"
done
echo "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$origin/oauth/mcp") POST /oauth/mcp"
```

Expect `200` for both discovery documents, `401` for the anonymous `POST`, and
anything except `200` for the health routes.

## Connect an assistant

Each assistant registers its own OAuth client through dynamic client
registration. Leave every client ID and secret field in the assistant empty,
and never enter the GitHub App values there.

### Claude

Add a custom connector in hosted Claude with the URL
`https://EXISTING_HOST/oauth/mcp`. See
[Claude connector authentication](https://claude.com/docs/connectors/building/authentication).

### ChatGPT

In ChatGPT on the web, open [Plugins](https://chatgpt.com/plugins), select the
plus button and **Add custom MCP server**. Enter a name and the URL
`https://EXISTING_HOST/oauth/mcp`, choose **OAuth** authentication, accept the
warning and select **Create as a plugin**. OpenAI keeps the current steps in
[Connect from ChatGPT](https://developers.openai.com/apps-sdk/deploy/connect-chatgpt).

- Whether you can add custom MCP servers, and whether they may write, depends
  on the ChatGPT plan and workspace settings; see
  [OpenAI's help article](https://help.openai.com/en/articles/12584461-developer-mode-apps-and-full-mcp-connectors-in-chatgpt-beta).
- ChatGPT asks for confirmation before each tool call that changes notes.
- ChatGPT registers once per connection and keeps that registration. If the
  service no longer has it, see `invalid_client` under
  [Troubleshoot sign-in](#troubleshoot-sign-in).

### Approve the sign-in

The service's consent screen opens first, then GitHub's sign-in. Approve only
a connection you started yourself in the last few minutes, and check that the
address credentials will be sent to belongs to that assistant: claude.ai for
Claude, chatgpt.com for ChatGPT. The application name is chosen by the
requester and is not verified. If you did not just add the connection, choose
Deny. Then sign in to GitHub with the configured account.

## Verify the connection

1. Run `oauth-check`, check the public routes as above, and confirm that
   existing MCP clients still work.
2. Connect each assistant you use, list its tools and perform a read.
3. Where the assistant allows writes, create, read and update a test note in a
   dedicated temporary notebook and try the attachment operations you need.
   Clean up through supported Joplin operations, touching only those test
   objects.
4. Restart the service with the same signing key and state directory. The
   assistants and existing MCP clients must keep working without a new
   sign-in.
5. After the access-token lifetime, and again after GitHub's 8-hour token
   lifetime, the assistants must continue without a new browser sign-in. Do
   not extract or log credentials.

Record the deployed version and results without credentials or note content.
The automated end-to-end suite covers expiry, refresh, replay and foreign
accounts; it cannot check your hostname, proxy or assistant settings. Finish
pending Markdown edits before direct writes, then pull to refresh the
workspace.

## Maintain and recover

- **Restarts and changes.** Settings, the allowed account and the signing key
  take effect after a restart. Keep the signing key and state directory across
  ordinary restarts. A new public origin also needs the matching App callback
  URL and new connections in both assistants.
- **Registration lifetime.** A registration in use stays valid: every sign-in
  and token refresh renews it, so it lasts as long as its grant. Unused for
  15897600 seconds (about 184 days), it expires together with its grant, as
  GitHub's refresh token does after six months without use. Then reconnect:
  Claude registers again by itself; in ChatGPT, delete the plugin and add it
  again.
- **Revoke all access.** Stop the service and run:

  ```bash
  joplin-md-sync mcp oauth-reset "${OAUTH_ARGS[@]}" --confirm-reset --json
  ```

  Restart, reconnect Claude, and delete and re-add the plugin in ChatGPT. The
  command needs the state lock and keeps settings and secrets. Revoke the
  GitHub-side grant under GitHub's **Authorized OAuth Apps** as well if
  needed. After losing or rotating the signing key, provision the new key and
  reset before reconnecting.
- **Backups and rollback.** Upgrade backups contain executables and units, not
  OAuth grants; keep the current state during a binary rollback. Restoring an
  older state snapshot can bring back revoked refresh grants, so rotate the
  signing key and reset afterwards. A rollback never reverses note changes
  already applied.

## Monitor OAuth access

The service writes security events to its log at default verbosity, without
tokens, codes, secrets or request content. On a headless installation:

```bash
journalctl --user -u joplin-md-sync -g oauth_audit
```

| Event | Meaning |
| --- | --- |
| `service_started`, `client_registered`, `consent_approved`, `token_issued`, `refresh_succeeded` | Normal connection activity. `client` is the first 8 characters of the client ID; `client_registered` adds `callback=claude` or `callback=chatgpt` |
| `consent_denied` | The consent screen was answered with Deny |
| `consent_rejected reason=session`, `callback_rejected reason=binding` | A consent or login completed in a browser that did not start it: a forged or shared link |
| `foreign_account github_id=N` | A different GitHub account tried to sign in |
| `refresh_denied reason=unknown_token` | A rotated, expired or revoked refresh token was presented; repeated events can mean a stolen token |
| `registration_rejected` | A refused registration: `reason=redirect_uri` for a foreign callback, `reason=chatgpt_connection_callback` for ChatGPT's per-connection callback, `reason=capacity` when too many registrations wait |
| `resource_denied`, `rate_limited` | Rejected tokens or exhausted rate budgets |
| `github_unavailable`, `login_denied`, `state_reset` | GitHub outages, refused logins and local grant resets |

Events that anyone can trigger are written at most once per minute for each
event, reason and callback; the next line reports the `suppressed` count. To revoke access
after a suspicious event, stop the service and run `mcp oauth-reset`.

## Troubleshoot sign-in

OAuth errors return a safe `error` and `error_description` without provider
responses or credentials.

| Description, status or event | Cause and action |
| --- | --- |
| `Only the hosted Claude and ChatGPT callbacks are permitted` | The client used another redirect URI, or a client registered for one assistant used the other's callback. Connect through the assistant itself |
| `registration_rejected reason=chatgpt_connection_callback` | ChatGPT fell back to a per-connection callback, which it does when the discovery documents it receives do not identify this server as the issuer. Check that the proxy passes `/.well-known/*` unchanged and that `--github-oauth-public-url` is the origin ChatGPT uses, then create the plugin in ChatGPT again |
| `invalid_client` in ChatGPT | The service no longer has the registration ChatGPT kept: the first sign-in was not finished within 30 minutes, the registration was unused for about 184 days, or `oauth-reset` ran. Delete the plugin in ChatGPT and add it again |
| `GitHub rejected the OAuth App configuration` (`500 server_error`) | GitHub refused the Client Secret or the callback URL. Check the secret file and that the App callback is exactly `https://EXISTING_HOST/auth/callback`, then restart. Existing grants are kept |
| `GitHub expiring token profile required` | GitHub returned no refresh token or token lifetimes. Enable expiring user tokens for the App, then reconnect |
| `GitHub account is not permitted` | A GitHub account other than the configured numeric ID signed in |
| `GitHub grant is invalid or expired` | The upstream grant was revoked or expired. Reconnect the assistant |
| `Invalid Host` | The proxy did not forward the configured public host; keep `proxy_set_header Host $http_host` |
| `503 temporarily_unavailable` | GitHub timed out, failed or rate limited the request. Retry after `Retry-After`. Refresh grants are kept, including when GitHub already rotated the grant before the identity check failed; an outage during the first sign-in needs a new sign-in |
| `Client registration capacity exceeded; retry later` | 64 registrations are waiting for an owner sign-in, usually from a registration flood. They expire after 30 minutes; established connections keep working |
| `Client capacity exceeded` (`invalid_client`) | 512 established clients are still live. Unused records expire and free their slots; otherwise stop the service, run `mcp oauth-reset --confirm-reset`, which revokes every local grant, and reconnect |
| `429` with `Retry-After` | A registration, token or browser-flow rate budget is exhausted. The budgets are separate, and each connected client refreshes from its own token budget; `rate_limited` events name the exhausted budget |
