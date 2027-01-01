# mailferret implementation plan

Implements `docs/ARCHITECTURE.md` (cited as A§n) and `docs/SECURITY.md` (`T-nn`, `L-nn`). Each task is one PR with its own tests, merged only after the review gate (§4).

## 1. Model and effort

| Work | Model / effort |
|---|---|
| Discovery | haiku / low |
| Research (verification spikes) | sonnet / medium: `mf-researcher` writes the note, `mf-implementer` runs the executable parts |
| Architecture / security | opus / high |
| Module implementation + tests | sonnet / medium; **sonnet / high for MIME/charset** (C1–C4) |
| Independent review (gate, §4) | opus / high, fresh agents per PR (`mf-reviewer` always, `mf-security-reviewer` unless docs-only, §4) |
| Docs | haiku or sonnet / low |
| Claude Code setup (plugin) | opus / medium |

Where a non-MIME task is security-heavy (guard, credentials, TLS), the extra scrutiny comes from the review gate, not a higher implementation tier.

## 2. Tasks

`Deps` lists tasks that must be merged first. `Threats` are the IDs whose verification the task must implement. The decisions and the ceiling confirmations (`L-20` allowance) left to a task are owned by `docs/STATUS.md` Open.

### Phase 2a: scaffold and spikes

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| F0 | Scaffold: `pyproject.toml` (uv, `src/` layout, entry point), `uv.lock`, ruff + `mypy --strict` + pytest config, `.gitattributes` (LF normalization), LICENSE, CI matrix (Linux/Windows/macOS × Python floor and latest), `uv lock --check`, dependency audit job, a personal-data grep job | — | T-13 | sonnet / medium |
| V1 | Spike: the imapclient/imaplib hook point for the command guard, read-side caps and pre-STARTTLS buffered bytes; ESEARCH exposure; pypdf knobs and the PDF worker memory cap per OS (Linux `RLIMIT_AS`, Windows `ctypes` job object, macOS) (A§10 items 1, 2, 10). Output: a short note in `docs/research/` and a throwaway prototype test | — | T-08, T-10 | sonnet / medium |
| V2 | Spike: GreenMail capabilities, auth-enabled users via `GREENMAIL_OPTS`, the TLS keystore/CA for `ca_file` tests, and whether APPEND preserves plus-address recipients (A§10 item 3) | — | T-07 | sonnet / medium |
| V3 | Spike: headless credential behaviour on WSL (`pass` with an expired agent cache under `--pinentry-mode=error`; a grandchild holding stdout; Secret Service bus discovery) (A§10 item 7) | — | T-17 | sonnet / medium |
| V4 | Spike: SDK text content beside structured output; plugin detection and same-name shadowing; Desktop `.mcpb` `type: uv`; subdirectory plugin root on claude.ai/Cowork; Bash/MCP PATH inheritance; `command -v` on Windows; `claude mcp add-json`; Cowork host vs VM; `${VAR:-default}` and env inheritance; `uvx --constraints`; `${CLAUDE_PLUGIN_ROOT}` in `allowed-tools`; agent allowlist excluding Skill/Agent; `CLAUDECODE=1`; out-of-plugin evals and `claude plugin disable`; Desktop config paths; `wsl.exe --exec` argument passing (A§10 items 4–6, 9, 11–22) | — | T-04 | sonnet / medium |

V1–V4 run in parallel with each other and with F0. Each pairs `mf-researcher` (docs and source questions, the note) with `mf-implementer` (prototype tests, GreenMail in Docker, `pass`/gpg on WSL, `claude` CLI checks). A spike that contradicts the design returns to an opus / high architecture update before dependent tasks start.

### Phase 2b: foundation

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| B1 | `config/`: schema, load/write, paths, env/flag override (an override naming a missing file gives no accounts, never the default path, with a test; A§7), `write`/`smtp` positions that validate only `enabled = false`, limits that can only lower | F0 | T-01, T-11 | sonnet / medium |
| B7 | `write/api.py`, `smtp/api.py` protocols (A§2.5) + the AST and import-graph tests that keep them implementation-free and unimported | F0 | T-10 | sonnet / medium |
| B2 | `providers/`: preset data (generic, hetzner), user presets, merge rules | B1 | — | sonnet / medium |
| B3 | `logging.py`: stderr-only, redaction set (raw, IMAP-quoted, PLAIN blob), LOGIN/AUTHENTICATE and continuation-line redaction, no mail-derived strings in records | F0 | T-03, T-21 | sonnet / medium |
| B4 | `credentials/` protocol, `Secret`, typed errors, the secret-acceptance rule (exit 0, readers at EOF, not empty, no CR/LF/NUL; T-02), `keyring` backend used only through a bounded probe subprocess started as `sys.executable -I -m` (test: a `keyring.py` planted in the data dir is never imported) after the bus-address pre-check, with backend selection and detection inside the probe (exact-class allowlist of OS-vault backends; fail/null/plaintext get a specific refusal, any other backend is refused as unlisted; a chainer is usable only if it is non-empty and every leaf is allowlisted; raw D-Bus errors as unavailable) and the same probe for `doctor` and `auth set` (`L-27`, `L-22`, `L-28` with the stderr flood test, A§2.1), the probe installs its own backend with `set_keyring` (`PYTHON_KEYRING_BACKEND` passed to the probe only; no `XDG_CONFIG_HOME` forwarded), writes on a stdin pipe fed by a daemon writer under the deadline, WSL detection, `<login>@<host>` entry key; the job object and the probe on windows and macos runners (A§10 item 23). The probe bound is tested by the retained mute-bus repro (V3 E6) | F0, B3, B6, V3 | T-01, T-02, T-03, T-11, T-17 | sonnet / medium |
| B5 | `credentials/` `command` backend: process-tree timeout (`L-14`) with daemon readers and a fail-closed return, output cap while reading (`L-22`), stderr and status channel kept to `L-28`/`L-29` (megabyte flood tests), minimal env, binding-record check, `set` on a stdin pipe fed by a daemon writer under `L-14`; `pass` recipe with `--pinentry-mode=error`, a gpg status channel (decides `pass_fds` or a 0600 `--status-file`, and how a gpg recipe is recognised to add it, A§2.1) and `locked` from status codes (A§2.1); tests include a `setsid` descendant holding stdout, a `set` child that neither reads stdin nor exits, a locked store through the real spawn path, and the `gpg2`/`GPG_AGENT_INFO` branch warm and expired in a throwaway `GNUPGHOME` (A§10 item 7); the job object for `command` on a windows runner (A§10 item 23) | B4, B6, V3 | T-02, T-03, T-11, T-17 | sonnet / medium |
| B6 | `limits.py` (top level, imported by every layer): the L-table as one frozen model, config merge | B1 | all `L-nn` | sonnet / medium |

### Phase 2c: content (pure, fixture-driven)

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| C0 | Fixture corpus, generators and Hypothesis strategies for MIME/charset/alias fuzzing (§3.1) | F0 | T-04, T-05, T-06, T-19 | sonnet / medium |
| C1 | `content/charset.py`, `headers.py`, `truncate.py`: fallback chain, RFC 2047/2231, codepoint-safe truncation, incremental tail handling, address formatting from imapclient `Address` fields (never `str(Address)`, A§2.2) | C0, B6 | T-19, T-05, T-21 | **sonnet / high** |
| C2 | `content/mime.py`: bounded BODYSTRUCTURE and MIME walk, part selection, per-part fault isolation | C1 | T-05 | **sonnet / high** |
| C3 | `content/html.py` + `Cf` stripping: hidden-content removal, then own text extraction on `lxml` (no `inscriptis`, see the survey), notes | C1 | T-04, T-18 | **sonnet / high** |
| C4 | `content/pdf_worker.py` + extractor registry (PDF, text, HTML) with subprocess limits; pypdf `Configuration` fields from `L-10`/`L-09`, found at runtime, with the test that no integer field exceeds `pdf_stream_bytes`, every program field (`jbig2dec_binary`) set to `None` with the fake-`jbig2dec` test, and the `PdfReader` constructor limits at pypdf's defaults (T-06); the Windows job-object and macOS `RLIMIT_AS` memory caps researched and run on windows and macos CI runners; cyclic page-tree and 100,000-page bombs (A§10 item 10) | C2, V1 | T-06 | **sonnet / high** |
| C5 | `aliases/` resolver: header priority, plus separator, domains, exact and wildcard match, aggregation | C1 | T-09 | sonnet / medium |

### Phase 2d: IMAP and query

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| D0 | Recording fake IMAP server for tests (scripted capabilities and responses, wire log) | F0 | T-07, T-08, T-10 | sonnet / medium |
| D1 | `imap/` connect, adding `imapclient` pinned exactly (`==`, A§2.2): TLS modes, STARTTLS rules with the buffered-bytes probe by feature (A§2.2), timeouts, capability parsing; the STARTTLS injection test on every supported Python minor | B6, D0, V1 | T-07 | sonnet / medium |
| D2 | `imap/` guard mixin on `_new_tag` + `send` with the fail-closed send gate, `{n+}` refused and `LITERAL+` hidden from imapclient, `ReadOnlyViolation` with a fixed reason, reset on abort and reconnect (A§6) + the hook-set self-check before the first connection, the per-session liveness checks and the unvetted-tag tripwire, one bypass test per hook (A§2.2, SECURITY §3 R5) + the `LITERAL+` hide test + typed breach errors that are never reconnected, no reconnect on an `L-11` or `L-12` timeout or the `L-13` shutdown (the deadline marks the session first), one connection attempt and at most one LOGIN per call on a breach or any of these, no connection used after the deadline (a socket opened by an uninterruptible connect is closed unused, A§2.2) + `ReadOnlySession` + per-command literal caps and the split response charge over `read` and `readline` (`L-26` literals plus lines, `L-32` line bytes), the per-line overhead constant in `limits.py` from a `tracemalloc` measurement, `untagged_responses` reset in `_new_tag`, the distinct-type flood test, the dense-token FETCH parse test (SECURITY T-08) + `imaplib._MAXLINE` from `L-20` + imapclient logging pin (including neutralising imaplib's `_log` and `_cmd_log` ring, T-02) and fixed error codes for library exceptions + `login` taking `str` only + deadline cancellation by socket shutdown (`L-13`); wire-survey, send-gate, read-cap, logging-pin, self-check and liveness tests on every supported minor (SECURITY §3) | D1 | T-02, T-03, T-08, T-10, T-21 | sonnet / medium |
| D3 | `auth/` protocol + `PasswordAuth`: mechanism choice from post-TLS capabilities, the `isascii()` branch with the T-02 test on the `imap/` login path, persistent auth-failed marker, no reconnect after a failure during the login phase (A§2.2); decides whether a non-ASCII login takes `AUTHENTICATE PLAIN` and whether an indeterminate outcome sets a time-boxed marker (T-16 residual risk) | B4, D2, D4 | T-02, T-03, T-16 | sonnet / medium |
| D4 | GreenMail harness: compose file `tests/integration/docker-compose.yml` (ephemeral host ports, a per-run project name passed with `-p`), auth-enabled users, CA, APPEND-based seeding from C0, two-account setup, per the V2 note's decisions and D4 requirements (image pinned by digest, the `ca_file` check through mailferret's TLS context, a `\Seen` control test, the plaintext port as a no-STARTTLS case). Capabilities GreenMail lacks are covered on D0 | V2, C0 | T-07, T-14 | sonnet / medium |
| D5 | `query/` folders + search: criteria list builder, SORT branch, windowed UID ranges so no response line exceeds `L-20`, ordered per window with the window in the paging cursor (A§2.6), FETCH batches shrunk to fit `L-26` (A§2.2), caps, has-attachment and alias post-filters (A§2.6, `L-23`–`L-25`) | D3, C5, D4 | T-08, T-09, T-14 | sonnet / medium |
| D6 | `query/` fetch + `get_message` assembly (A§3) | D5, C2, C3, D4 | T-05, T-08 | sonnet / medium |
| D7 | `query/` thread (THREAD=REFERENCES branch and header fallback) and attachments | D6, C4 | T-05 | sonnet / medium |

### Phase 2e: server and CLI

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| E1 | `server/` envelope (A§2.4 escaping) + output models + `CallToolResult` builder with the `L-19` count and trim | B6, C3 | T-04 | sonnet / medium |
| E2 | `server/` app and tools, annotations, instructions, errors incl. `not_configured`, exact tool-set test, `message_ref`, `search` `Field` descriptions with examples (replaces the rejected search-syntax skill) | E1, D5, D6, D7, D4 | T-04, T-10, T-14, T-21 | sonnet / medium |
| E3 | `cli/`: `serve`, `accounts list`, `auth set` (TTY check before `getpass`, `--stdin`, refused under `CLAUDECODE=1` or `CLAUDE_CODE_CHILD_SESSION`; refuses before any spawn a secret `get` would refuse; writes the binding record, clears the auth-failed marker), `auth retry`; the R5 self-check refusal test from `serve` | E2, B5 | T-01, T-02, T-03, T-10, T-11, T-16, T-20 | sonnet / medium |
| E4 | `cli/setup`: interactive (same TTY rules and secret refusal as `auth set`), preset or manual, read-only connection test; the R5 self-check refusal test from `setup` | E3, B2 | T-01, T-02, T-10, T-20 | sonnet / medium |
| E5 | `cli/doctor`: config, permissions, backend (incl. the keyring bus-address pre-check, the bounded probe and the backend it chose), connectivity, TLS, every visible registration (incl. a manual entry duplicating or suppressing a later plugin install) with its absolute launcher and constraints paths checked for existence and permissions, including the Linux-side launcher script of a `wsl.exe` Desktop entry, its owner and mode and its parent directory (A§9.5, A§9.6); the R5 self-check refusal test from `doctor` | E3, F2 | T-10, T-11, T-12, T-17 | sonnet / medium |

### Phase 2f: registration and plugin

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| F1 | `registration/` core: discovery, backup, atomic write, duplicate detection | B1, V4 | T-12 | sonnet / medium |
| F2 | `register claude-code` (via `claude mcp add-json`) + `register claude-desktop` (regular; MSIX only with `--desktop-config`; WSL→Windows through a generated `#!/bin/sh` launcher script with one `shlex.quote`d `exec` line, T-12; decides its location), `--print`, `--force` policy printing the plugin disable/uninstall command (decides whether the refusal stays), plugin detection reporting scope and `projectPath`, backup of the scope's file before `claude mcp add-json`, launcher selection, constraints file copied to the data dir (A§9.4, A§9.5, A§9.6) | F1, E3 | T-11, T-12 | sonnet / medium |
| P1 | Plugin skeleton: `plugin/` manifests, `.mcp.json` with pin and `--constraints`, constraints generation, marketplace, `claude plugin validate --strict` in CI, version-set check (A§9.4); decides whether `--exclude-newer` joins the pins (A§9.2) | E2 | T-13 | opus / medium |
| P2 | `mail-reader` agent and `doctor` skill per A§9.7 (enumerated tools plus `disallowedTools: Skill, Agent`, stop-if-missing, output contract, `maxTurns`; ground-truth branch accepting both tool prefixes, shell-tool branch for the `uvx` lookup, exact pre-approvals, MCP_TIMEOUT detection) + the CI test that the agent's tools equal the server's read tools; confirms A§10 items 17 and 18 under `--strict`, incl. whether `allowed-tools` accepts the exact PowerShell string | P1, E5 | T-04, T-15, T-18 | opus / medium |
| P3 | Plugin evals in `plugin/evals/` (`claude plugin eval`) with MCP mocks and the isolated invocation of A§9.8 (POSIX only; documents how Claude Code authenticates under the isolated `HOME`), incl. a synthetic injection mail through `mail-reader`, generated at eval time, never shipped and asking only for a harmless canary output; asserts that no mailferret server process or IMAP socket starts (A§10 item 24) and the agent's runtime tool list (no Skill, no Agent, nothing outside the plugin's mailferret tools; A§10 item 18), confirms that the `doctor` skill's pre-approved strings run without a prompt in a model run (A§10 item 17), with the user's `/smoke-test` as the backstop; needs no D0 (evals use mocks) | P2 | T-04, T-15, T-18 | opus / medium |

### Phase 2g: docs and release

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| G1 | README: install, setup, credentials per platform (incl. the WSL recipe and exporting `DBUS_SESSION_BUS_ADDRESS` for keyring), config reference, registration, generic MCP client setup, presets, zip-upload instructions for claude.ai (A§10 item 9), the T-18 residual risk | E5, F2, P2 | — | sonnet / low |
| G2 | Release workflow `release.yml` (A§9.4): tag gate → build with dist and wheel-coverage checks → uv-floor smoke → trusted publishing → exact-launch smoke from PyPI on three OSes → PyPI attestation check → bump PR that regenerates `constraints.txt`; the first release claims the PyPI name and is followed by the PR that adds the marketplace entry. In `ci.yml`: wheel coverage over the lock (`scripts/wheel_coverage.py`), uv-floor smoke per minor, audit of the shipped constraints, uv pinned in `plugin-versions`. The bump PR owns the Claude Code CLI pin of `plugin-validate`. Before the first tag: the `pypi` environment's tag-only policy and a `v*` tag ruleset (A§9.4). Unverified until a fork dry run: Claude Code's own spawn of `<`, `>`, `,` on Windows, GraalPy 3.13 against the range, the first real attestation. Changelog: a PR with user-visible changes adds a `changelog.d` fragment; the release PR folds them with `scripts/changelog.py --release X.Y.Z`, the tag gate refuses a missing section or a pending fragment, and the GitHub Release text is `scripts/changelog.py --notes` | P1 | T-13 | sonnet / medium |

### Phase 2h: writes

Design: A§2.5, A§6 (the write session), ADR 0001. `Deps` says what can run in parallel: W1, W2 and W4 at once, then W3 and W6, then W5 and W7, then W8, then W9, W10 and W12 together, W11 after W10, then W13, W14 last.

Rules for the phase:

- W13 and W14 go into the same release, so no write is enabled before its user docs exist.
- W7 and W8 create every file an operation needs as a stub marked `STUB = True`. An operation task edits only its own `write/<op>.py`, `server/write_tools/<op>.py` and their tests, never the engine, the gate, `limits.py`, the schema or the layering table; needing to is a finding about W7 or W8. The shared tests skip a stub; W14 asserts that none is left.
- Operation tests: `tests/unit/write/test_<op>.py` (fake server), `tests/unit/server/write_tools/test_<op>.py` (tool, preview, result), `tests/integration/test_write_<op>.py` (its GreenMail cases of §3.4). Every operation task covers, for its commands, the drop, timeout, deadline and `NO` cases of T-32, the hostile names of T-26 and the recheck cases of T-27. The scripted mailbox they share (folders, attributes, NAMESPACE, MOVE, COPYUID) is W7's, in `tests/support/write_boxes.py`.
- Every task keeps the read-only tests (SECURITY §3) green, and unchanged except where its row names the edit. The isolation of A§2.5.1 holds at every merge, not only after W8: a write module arrives together with its module check in `serve` and its import rule, and a rule is widened only for the importer that the same PR adds. W1 and W4 are refactors: no wire, tool-list or message change.

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| W1 | Seams on the read path. `imap/`: `GuardedSession` base under `ReadOnlySession`, the guard's command policy as a class attribute with today's grammar as the only value and the self-check that a read connection has it, one private connect path that takes the client and session class, `move` and `namespace` capability flags, and the LIST with `RETURN (SPECIAL-USE)`, which no read tool uses. `auth/` typed on `GuardedSession`. `query/`: `folder_entries` (server name, display form, delimiter, attributes) and `summaries` made public, the first typed on `GuardedSession`. Files: `imap/{session,guard,grammar,transport,selfcheck,capabilities,__init__}.py`, `auth/{protocol,password}.py`, `query/{folders,search,__init__}.py`. Tests: a replaced policy, on class or instance, refuses to connect; the new LIST on the wire, on every minor; the existing wire and guard cases unchanged | — | T-10, T-28 | sonnet / medium |
| W2 | `config/schema.py`: the write section of A§2.5.2 with its validation, the release constant and the test fixture; `limits.py`: L-94 to L-103. Tests: every default, bound and rejected form; the existing reserved-section tests in `tests/unit/{config,cli,server}` adapted | — | T-25, T-29 | sonnet / medium |
| W3 | `approval/`: `records.py`, `store.py`, `audit.py` (A§2.5.4, A§2.5.7), the layering node. Tests in `tests/unit/approval/`: file checks (owner, mode, symlink, FIFO, size, format, truncated), hash binding, replaced decisions, cleanup that spares young files, Windows access list, audit fields, rotation and removal per kind (a flood of proposals, a file in use) and write failures. Crosses L-98, L-101, L-102 | W2 | T-25, T-27, T-31 | sonnet / medium |
| W4 | Seams in `server/` and `cli/`: `server/app.py` takes its tool set, `instructions` and extra registrations per instance instead of from globals, and hands them its deadline and result-build scaffolding; `cli/terminal.py` gets the terminal gate out of `cli/auth.py`, as "require a terminal" plus "confirm". Tests: existing ones unchanged but for what the `tty` fixture of `tests/unit/cli/conftest.py` patches, plus a server built with an extra fake tool | — | T-10, T-20 | sonnet / medium |
| W5 | `cli/approve.py` (A§2.5.4), the discard of typed-ahead input in the shared "confirm" of `cli/terminal.py` (so `auth retry` and the bind have it too: its own changelog fragment; the `tty` fixture replaces it where a test has no real terminal), and in `doctor` the enabled operations per account and the state of the `approvals/` and `audit/` directories. Tests in `tests/unit/cli/`: every refusal (TTY on stdin and stdout, each variable, expired, missing, malformed), display of hostile values, default No, interrupt, withdrawal, and on a pseudo-terminal an answer sent too early. Crosses L-103 | W3, W4 | T-20, T-26, T-31 | sonnet / medium |
| W6 | `imap/write_grammar.py`, `imap/write_session.py` (A§6): `WriteScope`, the write policy, `WriteSession`, `connect_write`, `begin_write`, `COPYUID` (the rule of A§2.5.6) and response-code reading with bounds. Isolation: `mailferret.imap.write` in the module check of `server/serve.py` and in `test_serve_guard.py`, and a test in `tests/interfaces/` that no other module imports `imap/write_*`. Tests in `tests/unit/imap/`: the denied and malformed lines of T-28, order and dependencies, once-only use, every-minor run (§3.3), scope equality on the fake server's wire, LOGOUT and never CLOSE; `tests/support/imap_verbs.py` gets the write verbs | W1 | T-28, T-32, T-33 | sonnet / medium |
| W7 | `write/`: `api.py` (replaces the stub; `smtp/api.py` loses its `confirm` argument too), `engine.py` (proposals, rate, commit sequence, deadline mark, audit calls), `folders.py` (matrix, namespaces, name lookup), four operation stubs. Isolation, in `tests/interfaces/test_write_smtp_isolation.py`: `write/` leaves the three interface-only checks (entries, no implementation, no internal import), which stay for `smtp/`; that nothing outside `write/` imports it stays; `write/` becomes the one importer of `imap/write_*`. Tests in `tests/unit/write/` with a fake operation: each step of A§2.5.5, races, expiry on either clock, restart, one login (T-16), every outcome, every row of the code table (A§2.5.3); the whole folder matrix, the namespace shapes and the special-use cases of T-33. Crosses L-95, L-96, L-97 | W3, W6 | T-25, T-27, T-29, T-32, T-33 | sonnet / medium |
| W8 | `server/write_tools/__init__.py` (account policy from config, wiring, `commit_write`, result models, four stubs), the connector factory in `server/runtime.py`, to which `server/write_tools` passes `connect_write` (A§2.5.1), the new error codes, the gate and both module checks in `serve.py`, the restart warning on reload. Tests: the rules in `tests/interfaces/` widened to `server/write_tools` and complete as in A§2.5.1, `test_serve_guard.py` with `mailferret.server.write`, tool set and annotations for every subset of operations, `instructions` with and without writes, the read-allowlist survey with writes enabled, elicitation ignored | W4, W7 | T-15, T-25, T-28, T-30 | sonnet / medium |
| W9 | `create_folder` (A§2.5.6): path and name rules, prefix and delimiter, one `CREATE` per level, subscription. Owns the new-name cases of T-33 (an unlisted shared root too) and T-26, a parent missing without the option, a sequence refused in the middle. Crosses L-100, L-41 | W5, W8 | T-26, T-32, T-33 | sonnet / medium |
| W10 | `move` (A§2.5.6): both methods, preview, per-message outcome, new refs. Owns the `COPYUID` and partial-move cases of T-32, mixed and foreign refs (T-14), shared and special targets. Crosses L-94, L-99 | W5, W8 | T-14, T-27, T-29, T-32 | sonnet / medium |
| W11 | `trash` (A§2.5.6) on the move code of W10: target resolution. Owns the configured, single, missing and several Trash cases of T-33, and that `move` alone cannot reach that folder | W10 | T-32, T-33 | sonnet / medium |
| W12 | `delete_folder` (A§2.5.6): emptiness and child checks, last-moment STATUS, unsubscription. Owns the cases of T-34 | W5, W8 | T-27, T-32, T-34 | sonnet / medium |
| W13 | User docs and plugin texts: README, `docs/user/` (enabling, approving, WSL and data dir, permission rules, the residual risks of T-29, T-31, T-32 and T-34, what a partial or unknown result means), texts in `plugin/` that say mailferret never changes mail (worded to hold for the pinned older server too: read-only by default) | W9, W10, W11, W12 | T-15, T-31 | opus / medium |
| W14 | Enable: drop the release constant and its fixture, assert that no stub is left, one end-to-end GreenMail run of all four operations through `serve` and `approve`, the check of A§10 item 25, the changelog fragment | W13 | T-25, T-28, T-30 | sonnet / medium |

**Rename** (ADR 0001, amended 2027-01-01; issue #215). Design: `rename_folder` in A§2.5, A§6, T-35. W15, W16 and W17 at once, W18 after W15, then W19, W20, W21. The phase rules above hold, with W19 in the place of W7 and W8. Each row may touch only the files it names, so rows that run together share none.

| ID | Task | Deps | Threats | Model / effort |
|---|---|---|---|---|
| W15 | `limits.py`: L-104. `config/schema.py`: the operation, `max_rename_folders`, and a release constant that rejects `rename_folder` in the config, which a fixture in `tests/conftest.py` lifts for tests. `approval/audit.py`: the target field, the bounds on folders and count widened to the L-104 ceiling, and on steps to 1 + 2 x it. Tests in `tests/unit/config/`, `tests/unit/approval/` and `tests/unit/test_limits.py`: default, bounds, the rejected operation; the longest `result` line of a rename, with that many steps, fits L-101 | — | T-29 | sonnet / medium |
| W16 | `cli/approve.py`: the role `rename` with its `new_name` (entry as in A§2.5.4), the two methods, the short summary (A§2.5.4). Tests in `tests/unit/cli/test_approve.py`: the cases of T-26 | — | T-26 | sonnet / medium |
| W17 | `write/names.py`: the name, look-alike, prefix and below-Trash rules moved out of `write/create_folder.py` with no change in behaviour. `write/folders.py`: the rename column of the matrix, the affected folders of a source or the refusal, with the L-104 bound as an argument, checked before any per-folder rule. `tests/support/write_modules.py`: the module `names`. `tests/support/write_boxes.py`: `RENAME` and `LSUB` with the server behaviours of §3.4 (an unscripted verb gets an OK that changes nothing). Tests: `tests/unit/write/{test_names,test_folders}.py`, `tests/support/test_write_boxes.py` | — | T-33, T-35 | sonnet / medium |
| W18 | `imap/{write_grammar,write_session}.py`: the `RENAME` line, step and scope (A§6). `imap/session.py`: the LSUB reading. Tests in `tests/unit/imap/` and the verbs of `tests/support/imap_verbs.py`: the `RENAME` cases of T-28, `INBOX` as either name, a subscription step before the OK of the `RENAME`, the wire form on every minor. Crosses L-104 | W15 | T-28, T-35 | sonnet / medium |
| W19 | `write/{api,engine}.py`: the new name of a folder and of a folder state, the proposal entry of A§2.5.4, the check of plan against scope, L-104. `server/write_tools/__init__.py`: wiring, result fields, and a folder list that L-19 may not cut. Stubs `write/rename_folder.py` and `server/write_tools/rename_folder.py`. Tests: `tests/support/write_modules.py`, `tests/unit/write/{fakes,test_engine_*}.py`, the shared files of `tests/unit/server/write_tools/`. Crosses L-104 | W17, W18 | T-27, T-29, T-35 | sonnet / medium |
| W20 | `rename_folder` (A§2.5.6) in the two stub files, with the operation tests of the phase rules. Owns the cases of T-35 and those of T-27 and T-32 for its commands. Crosses L-41, L-104 | W19 | T-26, T-27, T-32, T-33, T-35 | sonnet / medium |
| W21 | Enable: drop the release constant, its fixture and its mention in A§2.5; user docs (`README.md`, `docs/user/`: both forms, what goes along, refs and subscriptions afterwards, filters, the residual risks of T-35) and the texts in `plugin/` that list the writes; the end-to-end GreenMail run of W14 extended by a rename; assert again that no operation is a stub (`tests/unit/server/write_tools/test_tool_set.py`, relaxed by W19); the changelog fragment | W16, W20 | T-25, T-35 | sonnet / medium |

## 3. Test strategy

### 3.1 Fixture corpus (C0)

Committed `.eml` files (small, synthetic, `example.com` only) plus generators for anything large or hostile:

- Charsets: UTF-8 umlauts and CJK; ISO-8859-1 and -15 labelled correctly and mislabelled; `windows-1252` labelled as `iso-8859-1`; Shift_JIS; an unknown charset label; invalid UTF-8; a part with no charset.
- Headers: RFC 2047 Q and B encoded words, adjacent encoded words, a broken encoded word, folded headers, RFC 2231 filenames with a continuation, duplicate headers, header-injection attempts.
- Structure: nested `multipart/mixed` > `alternative` > `related`; `message/rfc822` attachments; a missing end boundary; base64 and quoted-printable with errors.
- Content: HTML with hidden spans of each kind, bidi and zero-width characters, injection text in every field, a closing-delimiter forgery, remote images and links.
- Aliases: `Delivered-To`/`X-Original-To`/`To`/`Cc` combinations, plus-addresses, multiple alias domains, wildcard cases.
- Property-based (Hypothesis, dev-only): arbitrary bytes, charset labels, encoded words and alias header combinations through the `content/` and `aliases/` pure functions; no exception, valid `str`, length within limits (T-19).
- Generated at test time: MIME bombs (part count, depth), a huge header, PDF bombs (stream deflate bomb, page bomb, cyclic tree), a large plain PDF, a mail exceeding `L-01`.

### 3.2 Layers

| Layer | Runs on | What |
|---|---|---|
| Unit (pure modules) | Linux, Windows, macOS | `content/`, `aliases/`, `config/`, `credentials/` (in-memory and fake-command backends), `registration/` (temp dirs, fake platform roots) |
| Fake IMAP server (D0) | Linux, Windows, macOS | Guard wire and send-gate tests, capability branches GreenMail lacks (CONDSTORE, THREAD, SPECIAL-USE), TLS/STARTTLS failure modes, hostile responses, the AUTHENTICATE PLAIN leg of `test_login_redaction` (T-03, T-07, T-08, T-09, T-10) |
| GreenMail integration | Linux CI and local Docker | All tools end to end, `\Seen` and flags unchanged, two accounts, login failure without retry, `ca_file`, the plaintext port of a STARTTLS-disabled service as a no-STARTTLS case, STARTTLS with an untrusted certificate, the LOGIN leg of `test_login_redaction` |
| Plugin | Linux CI | `claude plugin validate --strict`, version-coupling check, evals with MCP mocks (P3, A§9.8) |

No test touches a real mailbox. Integration tests are marked and skipped when Docker is unavailable, with a visible skip reason.

### 3.3 CI

- Matrix: `ubuntu`, `windows`, `macos` × Python floor and latest: lint, `mypy --strict`, unit and fake-server tests, including the PDF worker memory-cap tests (C4).
- Every supported Python minor, not only floor and latest: the `imap/` private-API tests (guard wire survey and send gate, read caps, logging pin, STARTTLS probe, the hooks' self-check, liveness checks and tripwire; A§2.2).
- Linux only: GreenMail integration, plugin validation, the dependency audit, `uv lock --check`, the personal-data grep.

### 3.4 Writes

| Where | What |
|---|---|
| GreenMail (advertises MOVE and UIDPLUS; no SPECIAL-USE, no NAMESPACE; delimiter `.`) | Real `UID MOVE` with flags, dates and bodies kept; the copy fallback with `MOVE` masked in the parsed capabilities, for one and for several messages (GreenMail repeats the first pair in `COPYUID`, A§2.5.6); trash through a configured `trash_folder`; nested create with and without `create_parents`, SUBSCRIBE; delete of an empty folder, refusal with a message, with a `\Deleted` message and with a child; every folder and message outside the plan unchanged (the snapshot of `test_no_mutation`); a rename in place with folders below it and their subscriptions, and one from the top level to below an existing folder; every rename that changes the parent has `trash_folder` configured (no SPECIAL-USE); GreenMail puts a nested folder that is renamed to the top level under its old parent and answers OK, which must come out as `unknown`; propose tools change nothing; one full run through a `serve` process and a decision made by the `approve` command on a pseudo-terminal |
| Fake server (D0) | What GreenMail cannot show: `\Trash` and the other special-use attributes, none and several, and given only on `RETURN (SPECIAL-USE)`; `CREATE-SPECIAL-USE`, its `NO [USEATTR]` and an ignored attribute; NAMESPACE (the shapes of T-33), a NIL and a `/` delimiter, `\Noinferiors`, `\Noselect`, `\NonExistent`; no MOVE, no UIDPLUS; `COPYUID` forms; a rename of a nested folder to another parent, with children left behind, with missing parents created, with a folder created between the last LIST and `RENAME`, with a new name listed as unselectable, with an OK or a `NO` that the listing contradicts, with subscriptions kept, moved or refused by the server; a `NO` with each response code, part of a set moved, a `READ-ONLY` SELECT; a drop, stall or deadline before, during and after every write command; state changed between proposal and commit and between recheck steps; the wire of each commit against its plan |
| Unit | Records, store, audit, approval command, engine with a fake operation, write grammar (property test), folder matrix, path rules |
| Windows and macOS CI legs | `approval/` file rules and the fake-server suite |

## 4. Review gate (per PR)

1. CI green on every matrix job the task touches, before any reviewer starts.
2. Fresh opus / high agents review (`/review-module`): `mf-reviewer` (correctness, tests, design fit) always; `mf-security-reviewer` (SECURITY threats, limits, §6) unless every changed path, old and new names of renames included, is docs-only (`docs/**/*.md`, `README.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, excluding the normative `docs/SECURITY.md`, `docs/REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`, `docs/research/library-survey.md`, `docs/user/credentials.md`; anything else runs both). A failed (non-zero exit), empty or capped file listing (the API returns at most 3000 files; a listing at that cap) runs both, on every re-tier too. The tier is recomputed on every new head over the full PR file list; a required reviewer that has not yet run then runs on the full PR. Each gets the diff, the cited `T-nn`/`L-nn` and SECURITY §6, not the implementer's reasoning, and posts one review thread per finding. Each finding is fixed or explicitly answered.
3. For every cited threat, the reviewers check that its test fails when the mitigation is removed (mutation spot check).
4. At most 2 fix rounds. The reviewer that raised threads is resumed on the delta since its last reviewed SHA; the other reviewer's approve carries over only if that delta is docs-only, otherwise it is resumed too, on the delta only. The delta is classified with `git diff --name-only --no-renames <last-reviewed-sha> <head-sha>`; a failed or empty listing counts as not docs-only. Afterwards minors go to a follow-up issue and majors and blockers to a user decision; never merge with an open major or blocker.
5. Merge only with no open findings and every required reviewer's approve on the head, or on an earlier SHA with only a docs-only delta since. The merge pins the head SHA on which the gate was evaluated and passed (it may be ahead of a reviewer's approved SHA by a docs-only delta), recorded at that moment, not re-read at merge time.

## 5. Parallelism (worktrees)

The `Deps` column in §2 is the only schedule: any task whose dependencies are merged may start, each in its own git worktree, touching only its module, its tests and its fixtures. F0 and V1–V4 start together.

## 6. Checkpoint 2

Reached when all of:

- Every task through E5 and F2 is merged with its gate passed.
- The full unit and fake-server suite is green on Linux, Windows and macOS.
- The GreenMail integration suite is green against Docker GreenMail, including `test_no_mutation`, the LOGIN leg of `test_login_redaction` (its AUTHENTICATE PLAIN leg is in the fake-server suite), the two-account tests and the TLS `ca_file` tests.
- Every `T-nn` in SECURITY §4 has its verification test, and every `L-nn` has a test that crosses it (T-25 to T-34 and L-94 to L-103 came with phase 2h; T-35 and L-104 come with W15 to W21). The plugin-side parts of T-04, T-15 and T-18 are verified by P2 and P3 (`scripts/run_plugin_evals.py`, A§9.8); open: the subagent-mode tool list (not observable; `/smoke-test`), the PowerShell rule (manual, Windows) and the first CI run (needs the repository secret).
- `claude plugin validate --strict` passes on P1.

Plugin components (P2, P3), the README (G1) and the release (G2) follow Checkpoint 2.
