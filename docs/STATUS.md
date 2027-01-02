# Status

Phase: 0.4.0 is released on PyPI (tag `v0.4.0`) and pinned by the plugin; modules, CLI, plugin, evals, docs and the release workflow are merged. 0.5.0 is prepared on main (version, changelog); the tag follows once main CI is green.

## Done

- Phase 1 design approved at Checkpoint 1 (`docs/ARCHITECTURE.md` §11).
- Claude Code project configuration: `.claude/agents/mf-*`, `.claude/skills/`, `.claude/settings.json` (permissions, ruff/test/PII hooks), `.mcp.json` (Context7, development only), `scripts/pii_check.py` + `.githooks/` + `.github/workflows/pii-check.yml` (self-tests in `tests/tooling/`), `.gitattributes`.
- Phase 2a: F0 scaffold; spikes V1–V4 (notes in `docs/research/v1-…` to `v4-…`); the architecture update (ARCHITECTURE §10 marks every item resolved, decided or open).
- Phase 2b–2d: every PLAN module task through E5, F1, F2, P1, P2 and P3 (merged via its PR; `docs/PLAN.md` §2 has the task list).
- Release and docs: G2 (`release.yml`, A§9.4) and G1 (README and user docs).
- Install-smoke CI and a `workflow_dispatch` dry run of the release workflow (publish, smoke, attest and bump skipped).
- Releases 0.1.0 to 0.4.0 on PyPI (`CHANGELOG.md`), marketplace entry, install docs on PyPI.
- Hardening since: the architecture series (including the layering test, #95), security follow-ups, verification tests, the idle timeout (L-44), test, CI and repository hygiene, brand assets.
- Changes are recorded as `changelog.d/` fragments (#319); ADR 0001 (write approval policy, `docs/adr/`) accepted (#322); alias trust model note (#321).
- Hardening: aliases refuse Cs/Co/Cn in IDN labels (#313); one absolute end per call and a build slot per account (#315); escaped echoed names and a skipped lookup after a keyring error (#316); credentials test stabilisation, `read_only` allowlist and `SYSTEMROOT` handling (#318); unused `close_folder` removed (#320); layering allowlist for `content/` and `aliases/` (#323); envelope class table cap L-89 (#324).
- 0.2.0 carries alias trust labels (#332), registration backup limits (#331) and new hidden-content classes (#334).
- 0.2.1 carried alias provider presets (#333), secret-frame hygiene (#14) and pypdf/lxml updates (#353).
- 0.2.2 carried the hidden-content fixes #355 (#335), #364 (#337), #362 (#361) and #367 (#366).
- 0.3.0 carries the fix for text hidden only in dark mode (#371, issue #349).
- 0.3.0 carries mailbox writes, PLAN phase 2h (W1 to W14), opt-in per account and off by default (#207, #208, #214, #216, #217).
- 0.4.0 carries an optional special use when creating a folder (#214).
- 0.4.0 carries the hidden-content fix for custom properties read inside CSS math (#369).
- 0.5.0 carries folder rename (#215) and minor dependency updates (#440).
- Hardening since 0.1.4: see `CHANGELOG.md` sections `[0.2.0]`, `[0.2.1]`, `[0.2.2]`, `[0.3.0]`, `[0.4.0]` and `[0.5.0]`.

## Next

1. Tag and publish 0.5.0 (release flow in `CLAUDE.md`), then the plugin-pin PR.
2. Issue #374: judge cleaned characters and character references in CSS after the HTML parse, not in the raw source. In progress in PR #446.
3. One-time contributor setup: `git config core.hooksPath .githooks` (PII scan and tests on every commit).
4. Add the repository secret `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) or `ANTHROPIC_API_KEY`, then run `plugin-evals` once by `workflow_dispatch`; without a secret the workflow skips. This unblocks issue #218 (usage skills).
5. Manual checks only a user can run (see Open and ARCHITECTURE §10).

## Open

- Issue #50 (OpenSSF): the user submits the project at bestpractices.dev (ID 17229).
- Issue #218 (usage skills): blocked on the eval secret above.
- Writes (ADR 0001 as amended, A§2.5), not offered: drafts (#206), tidy (#209) and calendar invitations (#210) are deferred; flags and permanent deletion are not planned in an issue. The approval form in clients that support elicitation is #422, blocked on checking a client by hand (ADR 0001, OQ7).
- Issue #213 (native setup window): issues only, no code.
- Deferred: issue #279 (macOS doctor-registration test failures) and issue #305 (macOS: `test_the_worker_gets_no_path` fails on `__CF_USER_TEXT_ENCODING`).
- Issue #448: the first call after deleting a folder that was read can fail once on a server that closes the connection.
- Dependabot PRs #433, #435 and #436 wait until after the 0.5.0 release.
- Hidden-content follow-up: issue #374 (cleaning before the CSS parse; includes the Windows libxml2 attribute cut), in progress in PR #446.
- Manual check only: issue #308 (does Claude Desktop set `CLAUDECODE`, T-20).
- The branching and dev-version model after 0.1.0 is a deferred user decision.
- CI: macOS test jobs do not gate merges (user decision; the ruleset requires `scan` and `ci gate`, and its admin bypass is pull-request only); they run on the schedule and `workflow_dispatch`.
- The Claude Code CLI pin (`plugin-validate`, `plugin-evals`) is bumped by hand; Dependabot does not cover it.
- Open after P3 (ARCHITECTURE §10): item 17, the `PowerShell(Get-Command uvx)` rule on Windows (manual); item 18, the tool list of the agent started as a subagent is not observable (the `/smoke-test` is the backstop); item 24, an eval run with a valid token under the isolated `HOME` and the first CI run (needs the secret above).
- Item 23: the platform-keyring probe test counts only on a runner with a usable keyring.
- ARCHITECTURE §10 item 25 is observed with the pinned CLI in `claude -p`.
- Manual checks only a user can run: ARCHITECTURE §10 items 5, 7 (the client- or `wsl.exe`-launched part), 9, 14, 19, 21 and 22.
- Task-owner notes: issue #14 stays open.
- Parked: issue #10, commit-guard hardening. The guard stays best effort; `.githooks` and CI `scan` enforce.

## Contributor notes

- Windows: the git hooks find Python as `python3`, `python` or `py -3`. Where `python3` is the Microsoft Store stub, run the scanner as `py -3 scripts/pii_check.py`.
- Context7 (`.mcp.json`) is for development only. The pin covers the top-level package only: its npm dependencies are unpinned and resolved by `npx` on a cold cache, with no lockfile. Approve the server per user; never set `enableAllProjectMcpServers`.
- Native Windows needs a `cmd /c` wrapper for `npx`. Add a local-scope override with the version from `.mcp.json`: `claude mcp add-json -s local context7 '{"command":"cmd","args":["/c","npx","-y","@upstash/context7-mcp@<version>"]}'`.
- The Read/Edit denies in `.claude/settings.json` cover the default config, data and credential locations only. A config moved with `XDG_CONFIG_HOME` or `MAILFERRET_CONFIG` is not covered.
- Tooling self-tests: `python3 -m unittest discover -s tests/tooling -t .` (from the repo root).
