# Contributing

Thanks for your interest. Bug reports, fixes and focused features are welcome.

## Development setup

You need:

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- [LuaJIT](https://luajit.org/) (runs the mod unit tests)
- [StyLua](https://github.com/JohnnyMorganz/StyLua) 2.x and [Selene](https://github.com/Kampfkarren/selene) 0.32 (Lua format and lint)
- Docker, only for the integration tests and the local stack

```sh
git clone https://github.com/sidhaler/factorio-mcp.git
cd factorio-mcp
(cd bridge && uv sync)
scripts/check.sh
```

`scripts/check.sh` is the quality gate and **must pass** before you open a pull request. It runs
`stylua --check`, `selene`, the LuaJIT mod tests, `ruff check`, `ruff format --check`,
`mypy --strict`, `pytest -m "not integration"` and `pip-audit`.

Target: Factorio 2.1 Lua API for the mod, Python 3.12 for the bridge.

## Tests first

Write a failing test before the change, then make it pass. Bug fixes need a regression test.
Python tests live in `bridge/tests`, Lua tests in `mod/tests`.

## Integration tests

They need a running Docker daemon. The test harness builds the mod zip, starts a disposable
headless Factorio 2.1 container (`deploy/test/docker-compose.test.yml`, RCON on `127.0.0.1:27115`)
with a temporary data directory, and removes it afterwards:

```sh
cd bridge
uv run pytest -m integration
```

Without Docker the tests are skipped. They are not part of `scripts/check.sh`.

## Commits and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `test:`,
  `docs:`, `chore:`, `build:`.
- Keep a pull request focused on one change and update the docs and `CHANGELOG.md` when behaviour
  changes.
- Open the pull request against `main`, fill in the template and make sure CI is green.
- Security rules: never put secrets in code, tests, logs or docs; validate every input at the
  boundary; use parameterized SQL and allowlists over denylists. The mod must stay RCON-only.

Report vulnerabilities privately, see [SECURITY.md](SECURITY.md).
