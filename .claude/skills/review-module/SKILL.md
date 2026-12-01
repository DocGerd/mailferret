---
name: review-module
description: "Run the mailferret per-PR review gate (docs/PLAN.md §4) on a module PR once CI is green: mf-reviewer always, mf-security-reviewer unless the PR is docs-only, as fresh foreground agents, each posting its own PR review with one thread per finding."
argument-hint: "<module or task ID> [PR number]"
---

Review gate for: $ARGUMENTS

1. Resolve the PR (from the argument, else `gh pr list --head <branch>`), its branch, the PLAN task ID and the cited A§, T-nn and L-nn from `docs/PLAN.md` §2. Head SHA: `gh pr view <n> --json headRefOid --jq .headRefOid`; on a Projects-classic error use `gh api repos/{owner}/{repo}/pulls/<n> --jq .head.sha`. Wait until `gh pr checks <n>` shows CI green on all OSes (exit 0; 8 is pending) before any reviewer starts.
2. Tier by changed paths, failing closed: `gh api repos/{owner}/{repo}/pulls/<n>/files --paginate --jq '.[] | .filename, .previous_filename // empty'` (a rename counts old and new path). A failed (non-zero exit), empty or capped listing (the API returns at most 3000 files; a listing at that cap) runs both reviewers. `mf-reviewer` always runs. `mf-security-reviewer` is skipped only when EVERY listed path is docs-only: `docs/**/*.md`, `README.md`, `CONTRIBUTING.md` or `CHANGELOG.md`, excluding the normative `docs/SECURITY.md`, `docs/REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`, `docs/research/library-survey.md` and `docs/user/credentials.md`, which always run both. Any other path (`src/**`, `.claude/**`, `.githooks/**`, `.github/**`, `scripts/**`, `plugin/**`, `pyproject.toml`, `uv.lock`, `tests/**`, anything unknown) runs both. Re-tier on EVERY new head over the full PR file list: a required reviewer that has not yet run (e.g. a fix adds a non-docs path) runs on the full PR.
3. Spawn the reviewers in the foreground, each with only: PR number, branch, head SHA, task ID and cited IDs. Never pass the implementer's reasoning. With both, spawn them in ONE message (parallel tool calls, both foreground).
   - `mf-reviewer`
   - `mf-security-reviewer`
4. Each agent posts its own review on that head SHA, one inline thread per finding, and returns the review URL, its findings and its verdict. Do not post for them.
5. Run this skill inside the PR's shepherd agent (`mf-shepherd`), not the main session. The shepherd sends fixes to an implementer and re-verifies by resuming the reviewer that raised threads on the delta since its last reviewed SHA. The delta is classified with `git diff --name-only --no-renames <last-reviewed-sha> <head-sha>` (lists old and new path of renames); a failed or empty listing counts as not docs-only. The other reviewer's approve carries over only if that delta is docs-only (item 2 skip set); otherwise it is resumed too, on the delta only. At most 2 fix rounds; afterwards minors go to a follow-up issue and majors and blockers to a user decision. Never merge with an open major or blocker.
6. Merge once the gate passes: `gh pr merge <n> --rebase --match-head-commit <head-sha>`, without `--delete-branch` (the repo deletes merged branches). `<head-sha>` is the head SHA on which the gate was evaluated and passed (it may be ahead of a reviewer's approved SHA by a docs-only delta), recorded at that moment, never re-read at merge time.
7. Hand back at most 5 lines: the verdicts, review URLs, open threads, or a decision the user must make.

The gate passes only when every thread is fixed or explicitly answered and resolved, and every required reviewer has approved the head, or an earlier SHA with only a docs-only delta since. Fixes go to a fresh `mf-implementer`.
