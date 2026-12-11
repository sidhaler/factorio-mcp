# Changelog

All notable changes to this project are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- The MCP server instructions no longer assume anything about the players' experience; the
  assistant adapts its explanations to the players instead.

### Security

- The snapshot database and the audit log are now created like the token database: mode 0600,
  refusing a symlink, device or FIFO planted at the path. Existing files are tightened to 0600.
- `get_production_stats` validates the `surface` name in the bridge before calling the game.

### Fixed

- The snapshot database connection is closed on shutdown.
- Clients on MCP protocol 2026-07-28 no longer lock each other out with
  `too_many_concurrent_requests`. Each one kept a `subscriptions/listen` request open for its
  whole session, holding one of the 8 per-address in-flight slots. The bridge now answers listen
  with "method not found" at once; its tool list never changes, so there was nothing to listen
  for.

## [0.1.0]

First release.

### Added

- `mcp-advisor` Factorio 2.1 mod with RCON-only, read-only JSON commands: status ping, production
  statistics, research state, technology details, entity counts (event-driven counter with a
  recount check) and a sanitized chat relay.
- FastMCP bridge exposing ten MCP tools (`server_status`, `get_production_stats`,
  `get_research_status`, `get_technology_info`, `get_entity_counts`, `create_snapshot`,
  `list_snapshots`, `diff_snapshots`, `get_server_config`, `send_chat_message`) and three prompts.
- Snapshots of the factory, an hourly automatic snapshot and diff between snapshots or against the
  live game.
- Static bearer tokens with scopes, expiry, revocation and a `factorio-mcp token` CLI.
- Security controls: stateless HTTP, Host allowlist, request size cap, failed-auth lockout,
  per-client and global rate limits, audit log, chat sanitizing, config allowlist.
- Docker images for the bridge and an unprivileged Caddy proxy, a hardened production Compose
  override and a local end-to-end stack.
- Documentation: architecture, security model and deployment guide.

[Unreleased]: https://github.com/sidhaler/factorio-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/sidhaler/factorio-mcp/releases/tag/v0.1.0
