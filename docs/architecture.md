# Architecture

## Components

```mermaid
flowchart LR
    C[Claude client] -- "HTTPS, bearer token" --> P[Caddy]
    P -- "HTTP /mcp" --> B[Bridge: FastMCP]
    B -- "RCON (TCP)" --> G[Factorio server + mcp-advisor mod]
    B --- S[(data volume: tokens.sqlite3, snapshots.sqlite3, audit.log)]
    B -. "read-only mount" .- CFG[(server config + mods dir)]
```

- **Caddy** terminates TLS (ACME, TLS-ALPN-01 only), caps request bodies, adds security headers and
  proxies exactly one path, `/mcp`. It runs unprivileged and is not on the game network.
- **Bridge** (`bridge/src/factorio_mcp`) is a FastMCP server in stateless JSON mode. It
  authenticates tokens, enforces scopes and budgets, writes the audit log, talks RCON to the game,
  stores snapshots and reads the server configuration files.
- **Mod** (`mod/mcp-advisor`) registers RCON-only commands that return JSON.
- **Data volume** holds the token database (hashes only), the snapshot database and the audit log.

## Data flow of a tool call

1. The client sends a JSON-RPC `tools/call` over HTTPS with `Authorization: Bearer <token>`.
2. Caddy forwards `/mcp` to the bridge and sets `X-Forwarded-For`.
3. The failed-auth limiter and the Host allowlist run first, then token verification (database
   lookup on every call, so revocation is immediate) and the scope check.
4. Middleware writes an audit entry and charges the per-client budget.
5. The tool validates its arguments, asks the game through the mod client, validates the reply
   with typed models and returns structured data. Every failure is mapped to a stable
   `code: message` error.

## JSON-over-RCON protocol

The bridge sends a console command `/mcp_<name> <json object>` through RCON, and the mod replies
with one JSON line printed to the RCON connection.

Commands: `mcp_ping`, `mcp_production`, `mcp_research`, `mcp_tech`, `mcp_entities`,
`mcp_recount`, `mcp_chat`. Command names must match `mcp_[a-z_]{1,32}`; parameters are a single
JSON object (an empty object or nothing means no parameters).

Reply envelope:

```json
{ "v": 1, "ok": true,  "data": { } }
{ "v": 1, "ok": false, "error": { "code": "bad_request", "message": "..." } }
```

- **Versioning.** `v` is the protocol version (currently 1). The bridge refuses any other value
  with `protocol_mismatch`, so a bridge and a mod of different generations fail closed. The mod
  version is also reported by `server_status`.
- **Error codes.** `bad_request`, `not_found`, `internal`, `unavailable`, `protocol_mismatch`,
  `rate_limited`, `forbidden`. Unknown codes are mapped to `internal`. Error messages from the mod
  are treated as data: control characters are dropped and the length is clamped.
- **Missing mod.** A reply that is not JSON (Factorio prints "unknown command") becomes
  `unavailable: mcp-advisor mod is not installed or not loaded`.
- **Limits.** One RCON command is at most 8192 bytes; the bridge reconnects with exponential
  backoff (0.5 s up to 10 s).

## Why the mod is RCON-only

Every command handler returns immediately unless `cmd.player_index == nil`, which is true only for
the server console and RCON. Players who type `/mcp_ping` in the game get no output and no data.
Nothing secret is ever sent to the game, and the mod has no network access of its own.

## Deterministic lockstep

Factorio multiplayer is deterministic: all peers must compute the same state, so a mod must never
let state differ between peers. The mod follows these rules:

- It is read-only except for `mcp_chat`, which only prints text.
- Commands do not mutate game state; the only persisted state is the entity counter in `storage`.
- The counter is updated from entity build and destroy events whose handlers are registered
  unconditionally at load time, and `storage` is never touched while registering. Lazily rebuilt
  data lives in plain locals, not in `storage`, so loading a save cannot desynchronise peers.
- `mcp_recount` recounts a surface and reports the drift, as a consistency check of the counter.

## Snapshots and diff

A snapshot is a compact payload (tick, entity counts, per-item production totals, researched
technologies) stored in SQLite with a label and a kind. `auto` snapshots are taken every
`FMCP_SNAPSHOT_INTERVAL_S` seconds (default 3600, minimum 60; the last 200 are kept) and `manual`
ones are created by `create_snapshot` (the last 50 are kept). Labels are normalized and limited to
80 characters; a payload is limited to 5 MiB. `diff_snapshots` compares two stored snapshots, or
a stored one with the live state (which is not stored), and reports entity count changes, newly
researched technologies and the top changes in production.

## Server configuration allowlist

`get_server_config` reads `server-settings.json`, `map-settings.json`, `map-gen-settings.json` and
`mods/mod-list.json` from the read-only config mount. Only allowlisted keys are returned (for
example `name`, `max_players`, `autosave_interval`, difficulty, pollution and enemy settings, map
size, seed). Anything else, including `game_password`, `token`, `username` and RCON settings, is
dropped because the allowlist, not a denylist, decides. Files are size-capped at 1 MiB and read
errors are reported per file.

## Bridge configuration

Environment variables, all prefixed `FMCP_`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `FMCP_RCON_HOST`, `FMCP_RCON_PORT` | `factorio`, `27015` | RCON endpoint |
| `FMCP_RCON_PASSWORD_FILE` | `/factorio-config/rconpw` | File holding the RCON password |
| `FMCP_CONFIG_DIR` | `/factorio-config` | Factorio config dir; mods dir is `<config>/../mods` |
| `FMCP_DATA_DIR` | `/data` | Tokens, snapshots, audit log |
| `FMCP_LISTEN_HOST`, `FMCP_LISTEN_PORT` | `0.0.0.0`, `8000` | HTTP listener |
| `FMCP_TRUSTED_PROXY_CIDR` | `172.16.0.0/12` | Peers allowed to set `X-Forwarded-For` |
| `FMCP_ALLOWED_HOSTS` | empty | Comma-separated `hostname[:port]` Host allowlist |
| `FMCP_SNAPSHOT_INTERVAL_S` | `3600` | Automatic snapshot interval (>= 60) |
