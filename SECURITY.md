# Security policy

## Reporting a vulnerability

Please report vulnerabilities **privately** through GitHub: open the repository's **Security**
tab and choose **Report a vulnerability** (private vulnerability reporting). Do not open a public
issue or pull request for a security problem.

Include what you found, how to reproduce it, the affected version and the impact. You will get an
acknowledgement within a few days; fixes are coordinated with you before disclosure.

## Supported versions

Only the latest release receives security fixes.

| Version | Supported |
| --- | --- |
| 0.1.x | yes |

## Scope

In scope: the bridge (`bridge/`), the mod (`mod/mcp-advisor`), the sample deployment files in
`deploy/`, and the security controls described in [docs/security.md](docs/security.md)
(authentication, scopes, rate limits, lockout, sanitizing, config redaction, isolation).

Out of scope: vulnerabilities in Factorio itself, Docker, Caddy or other dependencies (report
those upstream), compromise of a host you already control, and findings listed under "Out of
scope" in the security model.
