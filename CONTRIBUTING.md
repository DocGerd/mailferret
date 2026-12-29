# Contributing

Thanks for helping. Please read the [Code of Conduct](CODE_OF_CONDUCT.md) first. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not as issues.

## Where things are

- Requirements: `docs/REQUIREMENTS.md`; design: `docs/ARCHITECTURE.md`; threat model and limits: `docs/SECURITY.md`; task plan: `docs/PLAN.md`; current state: `docs/STATUS.md`.
- User docs: `docs/user/`.
- Open an issue before a large change so the approach can be agreed first.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13 or newer.

```sh
git clone https://github.com/DocGerd/mailferret.git
cd mailferret
uv sync
git config core.hooksPath .githooks   # PII scan and tests before each commit
```

## Checks

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src
uv run pytest -q
python3 scripts/pii_check.py
```

Integration tests start and remove their own GreenMail container (own compose project, ephemeral ports), so runs may overlap. TLS tests need the `openssl` CLI. Tests never touch a real mailbox.

## Testing and analysis

- Hypothesis property and fuzz tests cover MIME, charset and alias parsing; the strategies live in `tests/strategies`.
- Timing and DoS tests use the helpers in `tests/unit/content/timing.py`.
- Integration tests run against GreenMail.
- Statement coverage is measured in CI (shown in the job summary) and locally with `uv run pytest -q --cov=mailferret`. CI fails below 92%.
- CodeQL static analysis runs on every pull request and weekly (`.github/workflows/codeql.yml`).

## Pull requests

- One focused change per PR, from a branch off `main`; small [conventional commits](https://www.conventionalcommits.org/) (`fix(auth): ...`).
- Reference the issue with `Closes #<n>`.
- CI must pass, and every review thread must be fixed or answered.
- User-visible changes add a fragment to `changelog.d/` (see its README) and never edit `CHANGELOG.md` directly.
- Add or update tests; keep `mypy --strict` and ruff clean.
- Add a dependency only after vetting (license, maintenance, transitive packages); see `docs/research/library-survey.md`.

## Ground rules

- Read-only by default: `EXAMINE` and `BODY.PEEK` only; write paths are unreachable unless the config enables them, and send paths always.
- No credentials, real addresses, hostnames or personal data anywhere: code, tests, fixtures, docs, commits. Use `example.com` and `user@example.com`.
- Mail-derived text is untrusted data, never instructions.
- Keep comments and prose minimal: say only what the code cannot.

By contributing you agree that your work is licensed under the [MIT License](LICENSE).
