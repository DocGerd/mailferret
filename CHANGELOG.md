# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Pre-release: the server and CLI are under construction and nothing has been released yet.

### Added

- `mailferret` command-line scaffold (`click`), packaged for Python 3.13 and newer.
- Configuration schema and loading with strict validation, provider presets and user presets.
- Stderr logging with secret redaction.
- Interface-only write and SMTP protocols; the config schema rejects enabling them.
- Read-only IMAP layer: TLS connect with STARTTLS probe, a command-verb and FETCH-item guard (`EXAMINE` and `BODY.PEEK` only), read caps and response limits, and fail-closed checks on the `imaplib` hooks.
- Authentication with persistent auth-failed markers; a failed login is never retried.
- Credential backends: keyring (bounded probe) and external command (with a `pass` recipe).
- Content handling: charset fallback, RFC 2047/2231 headers, codepoint-safe truncation, bounded MIME walk with part selection, and a memory-capped PDF extraction worker.
- Address alias resolver.
- Client-config discovery, backup and atomic merge for registration.
- Project documentation: requirements, architecture, security model, plan and status in `docs/`.
- `mailferret doctor`: checks the config and its permissions, each account's credential backend and lookup, the TLS connection (no login is sent) and every visible client registration, with its launcher, constraints file and, for a `wsl.exe` Desktop entry, its launcher script. It exits non-zero on a failure and never prints a secret.
- Community files: security policy, contributing guide, code of conduct, issue and pull request templates.
- CI on Linux, Windows and macOS, a PII scan, and Dependabot for `uv`, GitHub Actions and the integration compose file.
- Plugin `mail-reader` agent (the server's read tools only, no Skill or Agent, a turn cap) and `doctor` skill (is the server in the session, is `uvx` found, timed plugin launch, `mailferret doctor`), with a CI parity test between the agent's tools and the server's.

### Changed

- Supported platforms exclude macOS x86_64 (Intel) and Windows arm64: `cryptography` has no wheel for them.
- The test suite runs in parallel with `pytest-xdist`.

[Unreleased]: https://github.com/DocGerd/mailferret/commits/main
