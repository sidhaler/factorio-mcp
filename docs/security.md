# Security model

factorio-mcp is meant to be reachable from the internet, so it assumes hostile clients. This
document describes what it protects, from whom, and which controls do the work. To report a
vulnerability see [SECURITY.md](../SECURITY.md).

## Assets and actors

Assets: the game server (availability, integrity of the save), its RCON password and game
password, issued tokens, and the privacy of players and the factory.

Actors considered:

- an anonymous internet client that guesses tokens or floods the endpoint;
- a holder of a valid token with too much or too little scope (a leaked read token, a client that
  loops);
- a player who writes hostile text (names, labels) hoping a model will treat it as instructions;
- a compromised proxy or bridge container trying to reach the game.

## Authentication and authorization

- **Static bearer tokens.** A token is `fmcp_` plus 43 base64url characters (32 random bytes,
  256 bits). Only its SHA-256 digest is stored; the plaintext is shown once at creation. A fast
  hash is sufficient because the token has full entropy.
- **Strict format check first.** Malformed tokens are rejected before any database access.
  Lookups are parameterized and the stored digest is compared in constant time.
- **Scopes.** `factorio:read` for every read tool and snapshots, `factorio:chat` for
  `send_chat_message`. Tools a token cannot use are not offered to it.
- **Expiry and revocation.** Tokens may expire (at most 365 days). Revocation and expiry are
  checked in the database on every request, so `token revoke` takes effect immediately. Rows are
  never deleted, which keeps an audit trail.
- **CLI.** `factorio-mcp token create|list|revoke` run inside the bridge container. `create`
  prints only the token on stdout so it can be captured without being displayed.

## Transport and request handling

- **Stateless HTTP.** FastMCP runs in stateless JSON mode: no sessions, no session ids to hijack,
  no long-lived streams. `GET /mcp` is not served.
- **Host allowlist.** With `FMCP_ALLOWED_HOSTS` set, any other `Host` header gets 421. Loopback
  names and the listen address always pass (the healthcheck relies on this). `Origin` is not
  restricted: authentication is a bearer header only, so there are no ambient browser credentials
  to abuse.
- **Body cap.** Requests above 64 KB are refused (413), in Caddy and again in the bridge.
- **Only `/mcp`.** Caddy proxies the exact path and answers 404 for anything else.
- **Headers.** HSTS, `nosniff`, `Referrer-Policy: no-referrer`; the `Server` header is removed.
- **Failed-auth lockout.** After 20 failed attempts in 60 seconds from one client address, wrong
  tokens get 429 with `Retry-After` instead of 401. The lockout never blocks valid tokens: the
  request still reaches the auth layer, so a legitimate user behind the same address keeps working.
  IPv6 clients are grouped by /64, memory is bounded, and at most 8 requests per address run
  concurrently. `X-Forwarded-For` is honoured only from the trusted proxy CIDR and only its
  rightmost entry is used.

## Budgets and abuse control

All limits are token buckets.

- A general **per-client** budget (60 per minute, burst 20) is charged by every `tools/call`
  before the tool is even looked up, so unknown tools and invalid calls are not free.
- Snapshots and chat have a tighter **per-client** budget plus a **global** backstop, so many
  clients together cannot flood the game or the database.
- A rejected input does not consume the scarce snapshot or chat budget.

## Audit log

`audit.log` in the data volume (mode 600, rotating, bounded) gets one JSON line per call: time,
client id, tool name, success, error code, duration and a SHA-256 of the canonical arguments.
Tool names are taken from an allowlist of registered tools, so a client cannot inject arbitrary
text through a made-up tool name. Arguments, results and tokens are never logged; the hash only
lets calls be correlated. Repeated `rate_limited` entries from one client are coalesced into one
entry per window with a suppressed-count, so a flooding client cannot grow the log.

## Untrusted text

- **Chat.** Messages are Unicode-normalized (NFKC), control, format and invisible characters are
  removed, whitespace is collapsed, square brackets are replaced (no rich text), and length is
  capped at 300 characters. The mod neutralizes brackets and control characters again.
- **Player text in results.** Player names and snapshot labels are cleaned and returned under
  names such as `untrusted_player_names`. The server instructions and prompts tell the model to
  treat them as data, never instructions, to limit prompt injection through the game.
- **Mod replies.** Text coming from the mod is clamped and stripped of control characters; reply
  structure is validated with strict models, and validation details are never echoed.
- **Errors.** Errors have a stable `code: message` shape and never leak internals or stack traces.

## Configuration redaction

`get_server_config` uses an allowlist of keys. Passwords, tokens, usernames and RCON settings are
not on it, so they cannot leak even if a new secret key appears in a future Factorio version.

## Game side

The mod answers only RCON and console (`player_index == nil`) and never receives secrets. It does
not change game state apart from printing chat lines. The bridge never writes to the game
directory (mounted read-only) and has no admin tools.

## Container and network hardening

The sample production override applies, for both services: non-root user, read-only root
filesystem, `tmpfs` for `/tmp` with `noexec,nosuid`, all capabilities dropped,
`no-new-privileges`, memory and process limits, log rotation, no published ports for the bridge.

- **Network isolation.** The bridge is on the game's default network (RCON only, not published)
  and on a private `fmcp_internal` network shared with Caddy. It listens on its `fmcp_internal`
  address only. Caddy is not on the game network, so a compromised proxy cannot reach RCON, and
  nothing on the game network can reach the bridge. Verify this after deployment
  ([deployment guide](deployment.md)).
- **Real client addresses.** Caddy has a fixed address that is the only trusted proxy. The
  endpoint should be IPv4 only so Docker's proxy does not rewrite IPv6 clients to one gateway
  address (which would merge all clients into one lockout and budget bucket).
- **Port 80 closed.** Caddy uses only TLS-ALPN-01, so there is no plain-HTTP listener.

## Out of scope

- Compromise of the host or the Docker daemon, and anyone who can read the data volume or the
  RCON password file.
- Denial of service by volumetric network traffic; use your provider's protections.
- The content of the game itself: Factorio's own RCON and multiplayer security, and mods you
  install besides `mcp-advisor`.
- Abuse by token holders within their scope: a `factorio:chat` token can post chat messages
  (rate limited and sanitized) by design.
- Prompt-injection resistance of the model on the client side; the bridge only labels untrusted
  data.

## Operator notes

- **Never print the factorio container log unfiltered.** The `factoriotools/factorio` image
  echoes its command line, including `--rcon-password <secret>`, into the container log. Always
  filter it, for example `docker compose logs --tail 100 factorio | grep -v -i 'rcon-password'`,
  and never paste raw game logs into chats, tickets or notes.
- Keep the RCON password file (`rconpw`) at mode `600`, owned by the user the bridge runs as.
- Keep tokens in a password manager, create one per client, give them an expiry, and revoke any
  that may have leaked. Use `--scopes read` where chat is not needed.
- The data volume holds token hashes, snapshots and the audit log: treat backups as sensitive.
- Keep the DNS name IPv4 only unless you have enabled IPv6 on the internal network.
