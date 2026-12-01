# Library survey (input to the Phase 1 design)

Snapshot taken **2026-11-27** from PyPI JSON, pypistats.org, api.osv.dev, endoflife.date and the official docs. Every version, date and download figure below is as of that day; re-check before pinning. For a locked package `uv.lock` owns the resolved version, not this file. This file is the only copy of these figures (ARCHITECTURE §8 references it).

| Component | Choice | Version / date | License | Notes |
|---|---|---|---|---|
| Python | floor `>=3.13`, develop on 3.14 | 3.15.2 latest | PSF | Floor policy: SPEC 0, minors supported 3 years after release; revisit each October when a new minor ships. `platformdirs` needs 3.11+ |
| uv | `uvx mailferret` | 0.13.10 (2026-11-24) | MIT/Apache | `uvx --from <pkg> <cmd>` is still the documented pattern. The uv pin is `[tool.uv] required-version` in `pyproject.toml`; the `plugin-versions` job (`ci.yml`) and the `verify` and `bump` jobs (`release.yml`) repeat it as an explicit setup-uv version, and a test keeps them equal. The uv floor smoke has its own `UV_FLOOR`. Dependabot bumps none of them: bump by hand with the uv release |
| MCP SDK | official `mcp >=2.3,<3` | 2.3.0 (2026-10-02) | MIT | **v2 breaks v1**: `from mcp.server import MCPServer` (FastMCP renamed), types in `mcp-types`, `MCPError`, snake_case fields. Protocol `2026-07-28`; use `LATEST_HANDSHAKE_VERSION`. Tools: `@mcp.tool(annotations=ToolAnnotations(...))`, structured output from a pydantic return type, stdio is the default. Annotation fields are snake_case (`read_only_hint`, `destructive_hint`, `idempotent_hint`, `open_world_hint`; verified in the `mcp_types` API reference). Errors: raising `ToolError` (`mcp.server.mcpserver.exceptions`) returns `is_error=True` with the message in `content` and `structured_content` empty; `MCPError` is a JSON-RPC protocol error the model never sees; any other exception is a crash shown as `Error executing tool <name>`. A pydantic return fills both `content` (a text rendering) and `structured_content`; returning a `CallToolResult` directly sets both explicitly (validated against the output model). Sources: py.sdk.modelcontextprotocol.io servers/handling-errors, servers/structured-output, api/mcp_types |
| (rejected) fastmcp | — | 4.2.6 | Apache | heavy dependency tree, releases every few days |
| IMAP | `imapclient` (sync) | 4.3.0 (2026-11-17) | BSD-3 | socket timeout, `idle()`/`idle_check()`, `sort`, UIDs by default, `oauth2_login` (XOAUTH2). ESEARCH unverified |
| (rejected) aioimaplib | — | 2.0.3 | GPL-3.0 | license |
| (fallback) imaplib | stdlib | — | PSF | `idle()` only from 3.14 |
| HTML→text | `lxml` directly (own hidden-content removal and text extraction in `content/html.py`) | 6.1.3 (2026-09-02) | BSD-3 | no network (`no_network`, no DTD or entity loading by the HTML parser). `inscriptis` 2.7.7 is not adopted: it pulls `requests` and its chain (urllib3, certifi, charset-normalizer, idna), unvetted and unused, and certifi is MPL-2.0. Fallback: `justhtml` 3.18.0 (MIT, pure Python) |
| (rejected) html2text | — | — | GPL-3.0 | license |
| PDF text | `pypdf` | 7.2.0 (2026-11-26) | BSD-3 | pure Python. **Not bomb-hardened by default**: cap input bytes, pages and extracted chars, use a timeout or subprocess, lower `maximum_declared_stream_length`, never use the `[image]`/`[full]` extras |
| (rejected) pymupdf | — | — | AGPL | license |
| Credentials | `keyring` | 25.7.0 (2025-11-16) | MIT | macOS Keychain, Windows Credential Locker, Secret Service. **WSL: no backend by default** (NoKeyringError); detect the fail/null backend |
| WSL options | — | — | — | `keyrings.alt` (last release 2024, weak), `keyring-pass` (stale, needs gpg), gnome-keyring under WSLg (fragile, needs dbus+unlock), a password-command hook. No maintained WSL→Windows Credential Manager bridge; don't shell out to Windows binaries |
| Paths | `platformdirs` | per `uv.lock` | MIT | |
| CLI | `click` | 8.5.1 (2026-11-06) | BSD-3 | `typer` is fine but only a wrapper |
| Config | `pydantic` v2 | 2.14.4 (2026-11-19) | MIT | already a dependency of `mcp` |
| TOML | `tomllib` (read) + `tomlkit` (write) | 0.15.3 (2026-11-24) | MIT | tomli-w was dropped after vetting (see below) |
| Test IMAP server | GreenMail `greenmail/standalone` | 2.1.15 (digest `sha256:309ba544ea482e5d4265d09921cdab07c8dad2cc4481d715c9b8ff5d3f0a149f`) | Apache-2.0 | IMAP+IMAPS. Preload by APPEND in fixtures. Configured via `GREENMAIL_OPTS` / `GREENMAIL_ADDITIONAL_OPTS` / `JAVA_OPTS` (verified in the GreenMail docs); defaults are auth disabled and a self-signed certificate |
| Lint | `ruff` | 0.17.6 (2026-11-19) | MIT | |
| Types | `mypy --strict` | 2.4.1 (2026-10-28) | MIT | `ty` is still 0.0.x beta |
| Tests | `pytest` | 9.2.0 (2026-10-27) | MIT | |

Sources: pypi.org/pypi/<pkg>/json, endoflife.date/api/python.json, py.sdk.modelcontextprotocol.io (migration, structured-output), docs.astral.sh/uv/guides/tools, docs.python.org/3.14/library/imaplib.html, pypdf.readthedocs.io/en/stable/user/security.html, hub.docker.com greenmail/standalone, github.com/mjs/imapclient.

## Dependency vetting (policy check)

Policy: significant downloads (≥1M/month for core runtime deps), regular patch releases or a mature project with recent commits, actively maintained (not archived), no open OSV advisories. Runtime dependencies must be permissive (MIT/BSD/Apache/PSF-compatible). Dev/test-only tools may be weak copyleft (MPL-2.0, LGPL) if they pass the same health checks.

| Package | Verdict | Decision |
|---|---|---|
| mcp, imapclient, pypdf, platformdirs, click, pydantic, tomlkit, lxml, ruff, mypy, pytest | PASS | adopt |
| keyring | BORDERLINE (no release in 12 months, commits are recent, 157M downloads/month) | adopt; re-check if there is still no release by 2027-03 |
| tomli-w | BORDERLINE (no release or commit for ~10 months) | **replace with tomlkit** (writes and preserves comments; read with tomllib) |
| justhtml | BORDERLINE (185k downloads/month, single maintainer) | not a hard dependency; optional fallback at most |
| keyrings.alt | FAIL (no release since 2024, weak file store) | **reject** |
| pyright | BORDERLINE (community wrapper, downloads Node at runtime) | not used; mypy --strict |
| typer | PASS | not used; click is enough (typer adds rich + shellingham) |
| beautifulsoup4 | not needed | — |
| hypothesis | PASS as dev-only (MPL-2.0 weak copyleft, allowed for dev/test tools; version per `uv.lock`, 5329 files in the last 12 months, ~75.2M downloads/month, no OSV advisories) | **adopt, dev-only**: property-based MIME/charset/alias fuzzing (T-19) |
| secretstorage, jeepney (keyring, Linux) | PASS (BSD-3 / MIT, ~150M downloads/month, no OSV advisories; low release cadence, mature) | adopt as keyring transitives |
| pywin32-ctypes (keyring, Windows) | BORDERLINE (BSD-3, ~8M downloads/month, no OSV advisories, last release 2024-08) | accept as a keyring transitive; re-check with keyring |
| jaraco.classes, jaraco.functools, importlib-metadata (<3.12) (keyring) | PASS (MIT / Apache-2.0, >150M downloads/month, no OSV advisories) | adopt as keyring transitives (importlib-metadata not in the lock since the 3.13 floor) |
| jaraco.context (keyring) | PASS with a floor: two OSV entries (GHSA-58pv-8j8x-9vj2 / PYSEC-2026-1469, path traversal) affect 5.2.0 to <6.1.0; 6.1.2 is current | the lock must resolve `>=6.1.0`; the dependency audit enforces it |
| cryptography (mcp via pyjwt[crypto], every OS; also secretstorage on Linux; runtime) | PASS (Apache-2.0 OR BSD-3-Clause on PyPI; pyca; ~1.4B downloads/month, no advisories on the resolved version; compiled wheels: Linux manylinux/musllinux x86_64 and aarch64 for cp311-abi3 through cp315, macOS arm64 and Windows amd64 only) | adopt as a transitive of mcp (every OS) and of secretstorage (Linux). Verified with `uv pip install --dry-run --only-binary=:all:` on the locked set (3.13): resolves wheel-only on Linux x86_64 and aarch64, macOS arm64 and Windows x86_64; **no wheel on macOS x86_64 or Windows arm64**, which are therefore unsupported platforms (R§7) |
| cffi (cryptography, every OS; runtime) | PASS (MIT-0 on PyPI; ~1.3B downloads/month, no advisories; wheels for cp310 to cp315 incl. free-threaded on Linux, macOS and Windows) | adopt as a cryptography transitive |
| pycparser (cffi, every OS; runtime) | PASS (BSD-3-Clause on PyPI; pure-Python wheel; ~1.2B downloads/month, no advisories) | adopt as a cffi transitive |
| more-itertools (jaraco.classes, jaraco.functools, runtime) | PASS (MIT on PyPI; pure-Python wheel; ~256M downloads/month, no advisories) | adopt as a keyring transitive |
| zipp (importlib-metadata, runtime, Python <3.12 only) | PASS (MIT on PyPI; jaraco; pure-Python wheel; ~398M downloads/month, no advisories) | adopt as a keyring transitive; installed on 3.11 only (not in the lock since the 3.13 floor) |
| lazy-importer (importlib-metadata >=10.2, runtime, Python 3.11 only via keyring) | BORDERLINE (Apache-2.0 on PyPI; sole maintainer pganssle (CPython core developer); single release; no advisories; Trusted Publishing and PyPI attestations from github.com/pganssle/lazy_importer; PEP 810 backport, pure Python, no dependencies) | not a dependency: absent from `uv.lock` and the constraints since the 3.13 floor, so nothing to re-check; vet it again only if a lock ever lists it |
| backports-tarfile (jaraco.context, runtime, Python <3.12 only) | PASS (MIT per PyPI classifier; jaraco; pure-Python stdlib backport; mature, low cadence; no advisories) | adopt as a jaraco.context transitive; installed on 3.11 only (not in the lock since the 3.13 floor) |
| colorama (pytest, `sys_platform == 'win32'`; dev-only, absent from `plugin/constraints.txt`; click does not depend on it) | PASS (BSD-3, ~299M downloads/month, no OSV advisories; mature, last release 0.4.6 in 2022-10) | adopt as a dev-only transitive of pytest |
| uv_build (build backend, `[build-system]`) | PASS (MIT OR Apache-2.0 on PyPI; Astral, same release line as uv, 0.13.10 on 2026-11-24; first release 2025-02, ~20M downloads/month, no OSV advisories) | adopt as build backend. It sits in `[build-system].requires`, outside `uv.lock`, so `uv audit` does not cover it; it is bounded by the `<0.14` cap and the pinned uv in CI |
| ast-serialize (mypy, dev-only) | PASS (MIT on PyPI; mypyc project, 0.13.1 released 2026-10-17, first release 2026-01, 23 releases; ~114M downloads/month, no OSV advisories) | young but maintained by the mypy authors; adopt dev-only, never shipped |
| librt (mypy, dev-only) | PASS (MIT on PyPI; mypyc project, 0.17.0 released 2026-11-19, first release 2025-09, 34 releases; ~174M downloads/month, no OSV advisories) | young but maintained by the mypy authors; adopt dev-only, never shipped |
| @anthropic-ai/claude-code-linux-x64 (CI-only, `plugin-validate` job in `ci.yml` and `evals` job in `plugin-evals.yml`) | ACCEPTED (proprietary: `SEE LICENSE IN LICENSE.md`; Anthropic, published by npm trusted publishing from GitHub Actions; 2.1.333; the platform package of `@anthropic-ai/claude-code`, binary only, no install scripts) | adopt CI-only to run `claude plugin validate`; never redistributed or shipped. Pinned in both `ci.yml` and `plugin-evals.yml` by version and sha512 of the tarball (equal to the registry `dist.integrity`). Dependabot does not cover it: bump by hand with `npm view <pkg>@<ver> dist.integrity`, convert to hex, update the version and hash in both files |
| pydantic-core (pydantic, runtime) | PASS (MIT on PyPI; pydantic project, source in the pydantic repo, 2.50.5 released 2026-11-19, 165 releases since 2022-04; ~1,188M downloads/month, no OSV advisories; compiled Rust wheels) | adopt as a pydantic transitive; the pin follows pydantic |
| annotated-types (pydantic, runtime) | PASS (MIT on PyPI; 0.8.0 released 2026-07-23, 9 releases since 2022-05, repo not archived and pushed 2026-10; ~1,052M downloads/month, no OSV advisories; small pure-Python package) | adopt as a pydantic transitive |
| typing-inspection (pydantic, runtime) | PASS (MIT on PyPI; pydantic project, 0.4.5 released 2026-11-04, 11 releases since 2025-02; ~1,054M downloads/month, no OSV advisories) | adopt as a pydantic transitive |
| typing-extensions (pydantic, pydantic-core, typing-inspection, runtime; mypy, dev) | PASS (PSF-2.0 on PyPI; CPython typing team, 4.16.0 released 2026-07-02, 52 releases since 2017; ~1,827M downloads/month, no OSV advisories) | adopt as a runtime transitive of pydantic; also pulled in by mypy |
| pytest-xdist | PASS as dev-only (MIT; pytest-dev org; 3.8.0 released 2025-07-01, 71 releases since 2010; repo not archived, pushed 2026-11; ~221M downloads/month; no OSV advisories on the locked version, no PyPI-listed advisories; classifiers cover Python 3.9-3.13 and macOS/Windows/POSIX; newer Pythons confirmed by CI) | **adopt, dev-only**: parallel test runs (#71); tests/integration stays in one `xdist_group` under `--dist loadgroup` (fixed GreenMail ports) |
| execnet (pytest-xdist, dev-only) | PASS (MIT; pytest-dev org; 2.1.2 released 2025-11-12, 34 releases since 2009; repo not archived, pushed 2026-11; ~222M downloads/month; no runtime dependencies; no OSV advisories on the locked version, no PyPI-listed advisories) | dev-only indirect, never shipped; do not enable the xdist extras |
| Dev-only indirect packages of vetted tools, listed only: mypy-extensions, pathspec (MPL-2.0), pluggy, iniconfig, packaging, pygments (mypy, pytest), sortedcontainers (hypothesis; Apache-2.0, mature, last release 2021-05, no OSV advisories) | accepted on the strength of `uv.lock` plus the `uv audit` CI job; licenses checked on PyPI (MIT, MPL-2.0, Apache-2.0 OR BSD-2-Clause, BSD-2-Clause, Apache-2.0) | dev-only, never shipped; any new indirect package needs vetting before it is accepted |
| anyio (mcp, httpx2, starlette, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 4.16.0) | adopt as an mcp transitive |
| attrs (jsonschema, referencing, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 26.1.0) | adopt as an mcp transitive |
| idna (anyio, httpx2, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; BSD-3-Clause on PyPI; 3.20) | adopt as an mcp transitive |
| h11 (httpcore2, runtime; not on emscripten) | BORDERLINE (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 0.16.0; low release cadence, pure Python) | accept as an mcp transitive; re-check with mcp |
| httpcore2, httpx2 (mcp, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; BSD-3-Clause on PyPI; 2.16.2; Pydantic-maintained fork of httpx/httpcore, young) | adopt as mcp transitives; re-check cadence with mcp |
| httpx2-jsfetch (httpx2, runtime, emscripten only) | BORDERLINE (BSD-3-Clause on PyPI; 1.0; ~286k downloads/month, below the 1M bar; no OSV advisories; never installed on a desktop platform, present in `uv.lock` only for the marker) | accept as listed; re-check with httpx2 |
| truststore (httpx2, httpcore2, runtime; not on emscripten) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 0.10.5) | adopt as an mcp transitive |
| jsonschema (mcp, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 4.26.0) | adopt as an mcp transitive |
| jsonschema-specifications, referencing (jsonschema, runtime) | BORDERLINE (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 2025.9.1 and 0.37.0; same maintainer as jsonschema, small pure-Python packages) | accept as mcp transitives; re-check with jsonschema |
| rpds-py (jsonschema, referencing, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 2026.9.1; compiled Rust wheels) | adopt as an mcp transitive |
| mcp-types (mcp, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 2.3.0; same release line as mcp) | adopt as an mcp transitive |
| opentelemetry-api (mcp, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; Apache-2.0 on PyPI; 1.45.2) | adopt as an mcp transitive |
| pyjwt (mcp, runtime; extra `crypto` pulls cryptography) | PASS (no OSV advisories on the locked version; >1M downloads/month; MIT on PyPI; 2.15.1) | adopt as an mcp transitive |
| python-multipart (mcp, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; Apache-2.0 on PyPI; 0.0.34) | adopt as an mcp transitive |
| starlette, uvicorn, sse-starlette (mcp, runtime) | PASS (no OSV advisories on the locked version; >1M downloads/month; BSD-3-Clause on PyPI; 1.10.0, 0.55.0, 3.7.1; uvicorn not on emscripten) | adopt as mcp transitives; imported at `mcp` import time (sse-starlette imports uvicorn), but nothing binds or connects until an HTTP transport runs |
| pywin32 (mcp, runtime, Windows only) | PASS (no OSV advisories on the locked version; >1M downloads/month; PSF-2.0 on PyPI; 312) | accept as an mcp transitive on Windows only |
| Windows job objects (T-06, T-17) | no package: own stdlib `ctypes` code | pywin32 not adopted as a direct dependency (mcp pulls it transitively on Windows only) |

Transitive dependencies worth tracking:
- `mcp` pulls starlette, uvicorn, sse-starlette, httpx2, pyjwt[crypto] (cryptography on every OS), jsonschema and opentelemetry-api, even for stdio (each now has a row above). That cost is accepted, so budget for CVE churn and pin `mcp>=2.3,<3`.
- `lxml` has no runtime dependencies. `inscriptis` is not adopted (it pulls `requests` and four more packages, unused).
