# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.0] - 2027-01-02

### Added

- The `rename_folder` write operation renames a folder or moves it under another parent, off by default and approved with `mailferret approve`. Update every mailferret that reads your config, the Claude Code plugin included, before you edit it: an older release rejects the whole config if `operations` lists `rename_folder` or `max_rename_folders` is set, so its mail reading stops too. At the time of this release the Claude Code plugin still pins mailferret 0.4.0, until its own update. A change of parent needs `trash_folder` in the config or a folder of your own that the server lists as `\Trash` (#215).

### Changed

- The packaged dependency pins move to annotated-types 0.9.0, httpcore2 and httpx2 2.18.4 and rpds-py 2026.12.2 (#440).

## [0.4.0] - 2026-12-31

### Added

- `propose_create_folder` takes an optional `special_use` (`archive`, `drafts` or `sent`) where the server supports it (#214).

### Changed

- The packaged constraints pin moves to sse-starlette 4.0.3 (#424).

### Fixed

- An HTML element is now hidden, with all below it, where a CSS math function (`calc()`, `min()`, `max()`, `clamp()`) in a property mailferret checks for hidden text (such as `font-size`, `width` or `color`) reads through `var()` a custom property that holds a backslash, a control or space character that CSS does not count as whitespace (or a reference to one), or a comment together with a `+` or `-`. This also hides some text a browser shows, and a single stray ASCII control character that is not CSS whitespace, U+FFFE or U+FFFF, or a reference to one of these, to a surrogate or past the code space, elsewhere in the HTML hides every element with such a math `var()` in such a property, which can take the whole mail. Still open: text a browser keeps inside such an element that mailferret's parser places outside it (tracked in #14), a math function formed only by joining `var()` values, a literal U+0080 to U+009F or zero-width character in such a value, and, with the older libxml2 in the Windows packages, declarations after a reference that cuts the style attribute short (#369, #374).

## [0.3.0] - 2026-12-29

At the time of this release the Claude Code plugin still pins mailferret 0.2.2, until its own update. 0.2.2 rejects the whole config if an account's `write` section holds anything but `enabled = false`, so its mail reading stops too.

### Added

- Mailbox writes, off by default: an account that sets `[accounts.<id>.write]` can let an agent propose moving messages, moving them to Trash, creating a folder or deleting an empty one, and each proposal is carried out only after you approve it in a terminal with `mailferret approve`. Docs: https://github.com/DocGerd/mailferret/blob/main/docs/user/writes.md (#207, #208, #214, #216, #217).
- `mailferret doctor` lists the write operations each account enables and checks the `approvals` and `audit` directories (#406).

### Changed

- The packaged dependency pins move to cryptography 51, MCP SDK 2.4, sse-starlette 4, pypdf 7.4 and other updates (#387).
- With MCP SDK 2.4 or newer, text tool arguments are taken literally: JSON-looking text such as `null` or `[1]` is no longer decoded first, so `account="null"` is an unknown account (#401).

### Fixed

- Text hidden only under `@media (prefers-color-scheme: dark)` or `light`, a `<style media>` that names the feature, or a media condition that names it in a form not recognised, is now hidden (#349).
- A PDF is refused with `unsupported` and `memory_cap_unavailable` notes, instead of failing as `part_failed`, where the PDF worker's memory cap leaves no room to load its PDF reader, as on some free-threaded Python builds (#389).

### Security

- The confirmation of `mailferret auth retry`, and of `auth set` when it binds a `command` credential, now discards input typed or pasted before the question and refuses input that arrives just before it (#406).

## [0.2.2] - 2026-12-17

### Fixed

- Responsive font sizes that use a viewport, container or font-metric unit inside `min()`, `max()` or `calc()` (`min(5vw, 24px)`) are now hidden as unknown sizes, except an outermost `clamp()` whose first value is an absolute length of at least 8 pixels (`clamp(16px, 4vw, 32px)`, `clamp(12pt, calc(1vw + 8px), 18pt)`), which is read as before; a viewport or container size no longer resets a shrinking `em` chain; a number of any length no longer fails a message (#335).
- `font-size` math that is not a length (a number, or a product or quotient of lengths) and a size in `lh` or `rlh` are read as any size and hide, so they no longer clear a smaller size declared before them (#337).
- Font-size math whose numbers leave the range a browser holds (past single precision, or flushed to zero) is now hidden for exact values, products, sums, comparisons and a size carried across an unknown unit (`calc(1e39px*0 + 20px)`, `(1vw + 1e30px)*1e30*0`), and so is a nonzero `lh` read against a known size; a size math form a browser rejects outright is hidden too. Rounding and cancellation are not checked (#361).
- Font-size math with a binary `+` or `-` that lacks whitespace on both sides (`calc(10px+ 2px)`), which a browser rejects, is now hidden instead of read as a readable size (#366).

## [0.2.1] - 2026-12-17

### Added

- Built-in `mta-postfix` and `mta-exim` provider presets set the alias header order for Postfix- and Exim-style systems (#333).

### Fixed

- A credential read that fails during secret registration no longer leaves the secret in the frames of the failure's cause or context (#14).

### Security

- `pypdf` 7.3.1 limits the work spent on a PDF font's `/ToUnicode` CMap; `lxml` 6.2.1 brings upstream security fixes in APIs mailferret does not use (#353).

## [0.2.0] - 2026-12-04

### Added

- Aliases carry a `trusted` or `claimed` label (`aliases.own_mta`), `Received ... for` is read as a claimed fallback, non-NFC and case-folding look-alike local parts are skipped, and mixed-script aliases get a note (#332)

### Changed

- Registration keeps only the newest 3 backups of a client config, takes none of the project-scope .mcp.json, and refuses a dangling Windows directory junction like a dangling symlink (#331)

### Fixed

- Tool calls end at one absolute deadline covering reload and result build, an overrun result build blocks only its own account, and a reload with only unusable accounts no longer replaces the running runtime (#315)
- Registration and doctor errors escape echoed names and keys within the length cap, and doctor skips the secret lookup after a keyring error or timeout (#316)

### Security

- The envelope escape's code-point class table is capped (L-89) and refilled on demand (#309)
- Aliases refuse surrogate, private-use and unassigned codepoints in IDN labels, alias patterns and alias domains (#313)
- More hidden-content classes are now removed (low-contrast text, filters and blend modes, clip patterns, extreme spacing, compounding scales), and text is judged against both the light and the dark colour scheme (#334)

## [0.1.4] - 2026-12-03

### Security

- Hidden-text fail-closed round: the `all:` shorthand is read, `var()` fallback keywords fail closed for every modelled property, SVG default fill and `inherit` under a translucent parent are judged, and `<html>`/`<body>` tags after content, reopened formatting elements and self-closed non-void elements follow HTML5; new limits L-85 to L-88 bound the reopened-formatting walk and everything after a bound is hidden. Residual over-hiding (T-04): text after a styled formatting element that ends its parent is hidden when the mail holds markup the scanner cannot read (#299).
- Keyring credentials are read only from known-good backends (macOS Keychain, Windows Credential Locker, Secret Service, libsecret, KWallet); any other backend is refused with a hint to use the `command` credential source. Behaviour change: setups on another keyring backend must switch to `command` (#296).
- Alias matching handles internationalised domains: U-label and A-label spellings are compared in one canonical form, and anything that cannot be converted exactly stays as written (fail closed). A wildcard pattern without `@` now prefilters only on its literal run before the first wildcard (#297).
- Server hardening: the zero-account config reload runs under the L-13 deadline, and the many-notes dedupe is linear (#292); a session is closed when classifying a failure itself raises, and the frames of the whole exception chain of a failed `set` are cleared of secret residue (best effort, T-02) (#291).
- `register` refuses a dangling symlink as the data directory and fsyncs the backup, and cuts the echoed key in its duplicate-key error; `doctor` skips the credential lookup of a locked store (#294).

### Changed

- `mailferret doctor` reports a Claude Desktop MSIX install as `info` instead of a warning (#298).
- Internal: tests, tooling and content hygiene, docs sync, plugin pin to 0.1.3 (#289, #290, #293, #295, #300).

## [0.1.3] - 2026-12-02

### Security

- Hidden-text fixes: under a root colour scheme that admits no light, scheme-dependent system colours and text whose colour cannot be judged against the dark canvas are read as unknown (#252); styling of an element libxml2 closes early now carries to what follows, the replay models libxml2 2.14 and elsewhere (for example Windows wheels) more ordinary text may be hidden (fail closed) (#281); a premature `</body>` or `</html>` no longer lets a hidden element's following text show (#284).
- Delimiter runs are judged on the normalized view (compatibility forms of `<`, invisible characters between them); names, addresses and folder names strip the same invisible set; a stray U+FE0F after ASCII symbols is dropped (#265).
- Charset labels resolve only to an allowlist of text codecs, a partial tail is no longer misread, and dropped BODYSTRUCTURE parameters are noted (#268).
- Logging redacts the repr, ascii, bytes and JSON forms of the secret; logger class names, extras and handlers are hardened (#263).
- PDF worker hardening: config checked before parsing, fail closed on unknown fields, no `PATH` in the worker environment, Windows child started suspended into its job object, `doctor` probes with the configured cap (#267).
- Secret references are dropped from exception frames on failure paths (best effort, T-02), an unknown credential backend type fails closed, a relative `unix:path=` bus address is refused, and a locked Secret Service is reported (#269).
- `register` refuses an `env` key and duplicate JSON keys, fsyncs the directory, checks the constraints file's owner and mode, and resolves the data directory with `realpath` (#270).

### Added

- Attachments inside forwarded `message/rfc822` parts are listed and readable (#274).

### Changed

- Charset labels resolve through an owned table: the same decoding on every supported Python, real-mail labels kept, a few labels now decode via cp1252, cp949, gbk or cp932 (#273, #275).
- Terminal hints name the `uvx mailferret ...` form, and a TLS verification failure has its own text (#258, #272).
- The remaining resource bounds moved to `limits.py` as L-61 to L-84, values unchanged (#259).
- Internal: commit guard hardening and over-detection fixes, docs, CI, hooks, hygiene, CodeQL, coverage gate, plugin and uv pins, `.gitignore` coverage artefacts, workflow rules for every workflow, timing assertions skipped under coverage (#255-#257, #260, #271, #277, #278, #282, #285, #288).

## [0.1.2] - 2026-12-02

### Added

- Config reload works while zero accounts are configured, and the server names the `uvx` setup command (#235).
- `UNSELECT` leaves a folder when the server advertises it (#239).
- `mailferret register` warns when registering at project scope (#242).
- `dir()` lists the lazy attachment names (#240).
- Natural-phrasing baseline cases in the plugin evals (#250).

### Changed

- `mailferret doctor` wording, echo limits and backend-selection errors are clearer; echoed file values are bounded (#244).
- Logging scrubs extra key names, renders `IntEnum` arguments as values and silences the `lxml` GIL warning (#238).
- Tool results are built off the event loop and under the L-13 deadline (#240, #249).
- Internal: review gate, hooks (including replay test-skip hardening), merge guard, over-removal diff script, docs fixes and eval-runner hardening (#221-#229, #237, #243, #247, #253).

### Fixed

- `mailferret doctor`'s credential lookup is read-only: it no longer creates the data directory and refuses credential writes (#251).

### Security

- Hidden-text fixes: text under an unknown or dark backdrop, link colours and CSS-wide keywords is read correctly, and invisible fillers (U+2800, U+FFFC, stray U+FE0F) are stripped from HTML, attachment text and folder names (#233, #234, #248).
- Secret residue is cleared from session and command-backend frames (#236).
- Config validation rejects invisible characters and no longer echoes user-chosen keys or environment names in errors (#230).
- New limits L-59 and L-60 cap the file-derived values and finding lines `doctor` echoes (#244).

## [0.1.1] - 2026-12-01

### Added

- Claude Desktop plugin walkthrough and a guide-only setup skill (#205).
- Marketplace entry and post-0.1.0 install docs (#201).
- A GitHub Release is created for each published tag (#202).

### Changed

- Clearer `register`, `doctor` and `serve` messages (#197).

### Fixed

- Secret frames are cleared when the guard or a credential lookup fails with a `BaseException` (#198).
- The evals point `MAILFERRET_CONFIG` at an existing minimal config (#199).

## [0.1.0] - 2026-12-01

### Added

- `mailferret serve`: a read-only IMAP MCP server over stdio with the read tools `list_accounts`, `list_folders`, `search`, `get_message`, `get_thread`, `list_attachments`, `get_attachment_text` and `list_aliases`.
- Mail content is wrapped as untrusted data in delimiters, and hidden HTML content is removed.
- `mailferret setup`, `register` for Claude Code and Claude Desktop, `auth set` and `auth retry`, and `accounts list`.
- `mailferret doctor`: checks the config and its permissions, each account's credential backend and lookup, the TLS connection (no login is sent) and every visible client registration, with its launcher, constraints file and, for a `wsl.exe` Desktop entry, its launcher script. It exits non-zero on a failure and never prints a secret.
- Release workflow publishing to PyPI by trusted publishing, with build provenance attestations.
- Configuration schema and loading with strict validation, provider presets and user presets; interface-only write and SMTP protocols that the schema rejects enabling.
- Stderr logging with secret redaction.
- Read-only IMAP layer: TLS connect with STARTTLS probe, a command-verb and FETCH-item guard (`EXAMINE` and `BODY.PEEK` only), read caps and response limits, and fail-closed checks on the `imaplib` hooks.
- Authentication with persistent auth-failed markers; a failed login is never retried.
- Credential backends: keyring (bounded probe) and external command (with a `pass` recipe).
- Content handling: charset fallback, RFC 2047/2231 headers, codepoint-safe truncation, bounded MIME walk with part selection, and a memory-capped PDF extraction worker.
- Address alias resolver and client-config discovery, backup and atomic merge for registration.
- Plugin `mail-reader` agent (the server's read tools only, no Skill or Agent, a turn cap) and `doctor` skill (is the server in the session, is `uvx` found, timed plugin launch, `mailferret doctor`), with a CI parity test between the agent's tools and the server's.
- Project documentation, community files (security policy, contributing guide, code of conduct, templates), CI on Linux, Windows and macOS, a PII scan, and Dependabot for `uv`, GitHub Actions and the integration compose file.

### Changed

- Supported platforms exclude macOS x86_64 (Intel) and Windows arm64: `cryptography` has no wheel for them.
- The test suite runs in parallel with `pytest-xdist`.

[Unreleased]: https://github.com/DocGerd/mailferret/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/DocGerd/mailferret/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/DocGerd/mailferret/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/DocGerd/mailferret/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/DocGerd/mailferret/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/DocGerd/mailferret/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/DocGerd/mailferret/compare/v0.1.4...v0.2.0
[0.1.4]: https://github.com/DocGerd/mailferret/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/DocGerd/mailferret/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/DocGerd/mailferret/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/DocGerd/mailferret/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/DocGerd/mailferret/releases/tag/v0.1.0
