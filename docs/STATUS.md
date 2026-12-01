# Status

Phase: 2 (modules, CLI, plugin, evals, README and user docs and the release workflow are merged). Next: the first release (user actions below).

## Done

- Phase 1 design approved at Checkpoint 1 (`docs/ARCHITECTURE.md` §11).
- Claude Code project configuration: `.claude/agents/mf-*`, `.claude/skills/`, `.claude/settings.json` (permissions, ruff/test/PII hooks), `.mcp.json` (Context7, development only), `scripts/pii_check.py` + `.githooks/` + `.github/workflows/pii-check.yml` (self-tests in `tests/tooling/`), `.gitattributes`.
- Phase 2a: F0 scaffold; spikes V1–V4 (notes in `docs/research/v1-…` to `v4-…`); the architecture update (ARCHITECTURE §10 marks every item resolved, decided or open).
- Phase 2b–2d: every PLAN module task through E5, F1, F2, P1, P2 and P3 (merged via its PR; `docs/PLAN.md` §2 has the task list).
- Release and docs: G2 (`release.yml`, A§9.4) and G1 (README and user docs).
- Install-smoke CI and a `workflow_dispatch` dry run of the release workflow (publish, smoke, attest and bump skipped).
- Hardening since: the architecture series (including the layering test, #95), security follow-ups, verification tests, the idle timeout (L-44), test, CI and repository hygiene, brand assets.

## Next

1. One-time contributor setup: `git config core.hooksPath .githooks` (PII scan and tests on every commit).
2. First release (user actions, A§9.4): register the PyPI pending trusted publisher (this repository, `release.yml`, environment `pypi`), then push the `v0.1.0` tag; the `pypi` environment needs a maintainer approval at publish.
3. After the release: the bump PR adds the marketplace entry (A§9.4) and switches the README install lines to `uvx mailferret setup` and `uv tool install mailferret`, dropping the "until the first release" notes (a published PyPI page is frozen).
4. Add the repository secret `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) or `ANTHROPIC_API_KEY`, then run `plugin-evals` once by `workflow_dispatch`; without a secret the workflow skips.

## Open

- Decisions for the user: the OpenSSF maintainer answers on issue #50.
- First PyPI release: not yet published; a TestPyPI run was skipped.
- Issue #120 is still open; what remains is the real first release.
- CI: macOS test jobs do not gate merges (user decision; the ruleset requires only `scan`); the matrix tiering is a separate PR.
- The Claude Code CLI pin of `plugin-validate` is owned by the post-release bump PR checklist.
- Open after P3 (ARCHITECTURE §10): item 17, the `PowerShell(Get-Command uvx)` rule on Windows (manual); item 18, the tool list of the agent started as a subagent is not observable (the `/smoke-test` is the backstop); item 24, an eval run with a valid token under the isolated `HOME` and the first CI run (needs the secret above).
- Item 23: the platform-keyring probe test counts only on a runner with a usable keyring.
- Manual checks only a user can run: ARCHITECTURE §10 items 5, 7 (the client- or `wsl.exe`-launched part), 9, 14, 19, 21 and 22.
- Task-owner notes: issue #14 stays open.
- Parked: issue #10, commit-guard hardening. The guard stays best effort; `.githooks` and CI `scan` enforce.

## Contributor notes

- Windows: the git hooks find Python as `python3`, `python` or `py -3`. Where `python3` is the Microsoft Store stub, run the scanner as `py -3 scripts/pii_check.py`.
- Context7 (`.mcp.json`) is for development only. The pin covers the top-level package only: its npm dependencies are unpinned and resolved by `npx` on a cold cache, with no lockfile. Approve the server per user; never set `enableAllProjectMcpServers`.
- Native Windows needs a `cmd /c` wrapper for `npx`. Add a local-scope override with the version from `.mcp.json`: `claude mcp add-json -s local context7 '{"command":"cmd","args":["/c","npx","-y","@upstash/context7-mcp@<version>"]}'`.
- The Read/Edit denies in `.claude/settings.json` cover the default config, data and credential locations only. A config moved with `XDG_CONFIG_HOME` or `MAILFERRET_CONFIG` is not covered.
- Tooling self-tests: `python3 -m unittest discover -s tests/tooling -t .` (from the repo root).
