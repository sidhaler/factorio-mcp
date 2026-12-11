# factorio-mcp

[![CI](https://github.com/sidhaler/factorio-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/sidhaler/factorio-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Let Claude read a remote **Factorio 2.1** multiplayer server through the
[Model Context Protocol](https://modelcontextprotocol.io) and give advice: what to research next,
what to build, where the bottlenecks are.

factorio-mcp is a small Factorio mod (`mcp-advisor`) plus a Python bridge built on FastMCP. The
bridge talks to the game over RCON, exposes a read-only set of MCP tools over HTTPS, and offers a
rate-limited chat relay so Claude can answer in the game. It is designed to run next to an existing
`factoriotools/factorio` Docker deployment and to be safe to expose on the internet.

## Features

Ten MCP tools. Everything is read-only except the snapshot store and the chat relay.

| Tool | Scope | What it does |
| --- | --- | --- |
| `server_status` | `factorio:read` | Game and mod versions, tick, surfaces, who is online |
| `get_production_stats` | `factorio:read` | Per-minute production and consumption of items or fluids |
| `get_research_status` | `factorio:read` | Current research, queue, researched and available technologies |
| `get_technology_info` | `factorio:read` | Cost, prerequisites and unlocks of technologies (paged) |
| `get_entity_counts` | `factorio:read` | How many of each entity the players have built, per surface |
| `create_snapshot` | `factorio:read` | Store a labelled snapshot of the factory |
| `list_snapshots` | `factorio:read` | List stored snapshots, newest first |
| `diff_snapshots` | `factorio:read` | What changed between two snapshots, or a snapshot and now |
| `get_server_config` | `factorio:read` | Allowlisted server, map and mod settings (never secrets) |
| `send_chat_message` | `factorio:chat` | Post a short sanitized message to the in-game chat |

It also ships three prompts (`recommend_research`, `what_to_build_next`, `brief_for_new_player`)
and takes an automatic snapshot every hour so changes over time can be compared.

Security highlights: static bearer tokens (256-bit, stored only as SHA-256), scopes, expiry and
revocation, stateless HTTP, Host allowlist, request size cap, failed-auth lockout, per-client and
global rate limits, an audit log, sanitized chat, and a hardened container layout. See
[docs/security.md](docs/security.md).

## Architecture

```mermaid
flowchart LR
    C[Claude client] -- "HTTPS + bearer token" --> P[Caddy reverse proxy]
    P -- "HTTP, /mcp only" --> B[factorio-mcp bridge]
    B -- "RCON" --> G[Factorio server]
    G --- M[mcp-advisor mod]
    B --- D[(tokens, snapshots, audit log)]
```

The bridge translates each tool call into a JSON-over-RCON command handled by the mod. Details in
[docs/architecture.md](docs/architecture.md).

## Requirements

- A Factorio **2.1** server, ideally the `factoriotools/factorio` Docker image, with RCON enabled.
- Docker with Compose on the server host, and a DNS name pointing at it (for HTTPS).
- For development: Python 3.12, [uv](https://docs.astral.sh/uv/), LuaJIT, StyLua, Selene; Docker for
  the integration tests.

## Quick start

1. Install the mod on the server and on every client (see below).
2. Deploy the bridge and Caddy next to your Factorio container: [docs/deployment.md](docs/deployment.md).
3. Create a token on the server and connect Claude Code:

```sh
# on the server: prints the token once on stdout
docker compose exec -T bridge factorio-mcp token create --name claude-code --scopes read,chat --expires 90d

# on your workstation: read the token without echo, then register the server
printf 'Token: '; read -rs FMCP_TOKEN; echo
claude mcp add --transport http factorio https://mcp.example.com/mcp \
  --header "Authorization: Bearer ${FMCP_TOKEN}"
unset FMCP_TOKEN
```

Use `--scopes read` for clients that must not post to the chat.

## Installing the mod

The mod [`mcp-advisor`](https://mods.factorio.com/mod/mcp-advisor) registers RCON-only commands.
Factorio requires every player to run the **same mod version, byte for byte**, as the server.

- **Server:** download `mcp-advisor_<version>.zip` from the
  [mod portal](https://mods.factorio.com/mod/mcp-advisor) or the GitHub Releases page (both carry
  the same file; compare the SHA-1 with the one shown on the portal), put it into the server's
  `mods/` directory and enable it in `mod-list.json`.
- **Players:** join the server and accept **Sync mods with server**; the game downloads the mod
  from the portal. A freshly published release can take a while to appear in the portal's mod list
  that the game uses; until then the dialog lists it under *Not on mod portal*. In that case copy
  the zip by hand into the Factorio `mods/` directory (Windows: `%APPDATA%\Factorio\mods`, macOS:
  `~/Library/Application Support/factorio/mods`, Linux: `~/.factorio/mods`) and **restart the
  game**: Factorio reads the `mods/` directory only at startup.
- `scripts/build_mod.sh` builds the zip reproducibly (sorted entries, fixed timestamps), so a
  build of a released tag has the same SHA-1 as the published file.

## Development

```sh
scripts/check.sh   # stylua, selene, luajit tests, ruff, mypy --strict, pytest, pip-audit
```

The integration tests (`bridge/tests/integration`, marker `integration`) need Docker: they start a
disposable Factorio test server. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Project layout

```
bridge/        Python FastMCP bridge (src/factorio_mcp, tests, Dockerfile)
mod/           Factorio mod (mcp-advisor) and its Lua unit tests
deploy/        caddy image, production override, local end-to-end stack, test container
docs/          architecture, security model, deployment guide
scripts/       check.sh (quality gate), build_mod.sh
```

## Roadmap

- OAuth / pairing flow so claude.ai and the mobile apps can connect, not only Claude Code.
- Map and bottleneck analysis (logistics, throughput, blueprints of what is missing).
- Admin actions (for example saving the game), only behind explicit per-action approval.

## License

[MIT](LICENSE). Not affiliated with Wube Software. Factorio is a trademark of Wube Software.
