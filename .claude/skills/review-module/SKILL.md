---
name: review-module
description: "Run the mailferret per-PR review gate (docs/PLAN.md §4) on a module PR once CI is green: mf-reviewer always, mf-security-reviewer unless the PR is docs-only, as fresh foreground agents, each posting its own PR review with one thread per finding."
argument-hint: "<module or task ID> [PR number]"
---

Review gate for: $ARGUMENTS

1. Resolve the PR (from the argument, else `gh pr list --head <branch>`), its branch, the PLAN task ID and the cited A§, T-nn and L-nn from `docs/PLAN.md` §2. Head SHA: `gh pr view <n> --json headRefOid --jq .headRefOid`; on a Projects-classic error use `gh api repos/{owner}/{repo}/pulls/<n> --jq .head.sha`. Wait until `gh pr checks <n>` shows CI green on all OSes (exit 0; 8 is pending) before any reviewer starts.
2. Tier by changed paths (`gh pr diff <n> --name-only`), failing closed. `mf-reviewer` always runs. `mf-security-reviewer` is skipped only when EVERY changed path matches `docs/**/*.md`, `README.md`, `CONTRIBUTING.md` or `CHANGELOG.md`. Any other path (`src/**`, `.claude/**`, `.githooks/**`, `.github/**`, `scripts/**`, `plugin/**`, `pyproject.toml`, `uv.lock`, `tests/**`, anything unknown) runs both.
3. Spawn the reviewers in the foreground, each with only: PR number, branch, head SHA, task ID and cited IDs. Never pass the implementer's reasoning. With both, spawn them in ONE message (parallel tool calls, both foreground).
   - `mf-reviewer`
   - `mf-security-reviewer`
4. Each agent posts its own review on that head SHA, one inline thread per finding, and returns the review URL, its findings and its verdict. Do not post for them.
5. Run this skill inside the PR's shepherd agent (`mf-shepherd`), not the main session. The shepherd sends fixes to an implementer and re-verifies by resuming only the reviewer that raised threads, on the delta since its last reviewed SHA. At most 2 fix rounds; afterwards minors go to a follow-up issue and blockers to a user decision.
6. Merge once the gate passes: `gh pr merge <n> --rebase --match-head-commit <head-sha>`, without `--delete-branch` (the repo deletes merged branches).
7. Hand back at most 5 lines: the verdicts, review URLs, open threads, or a decision the user must make.

The gate passes only when every thread is fixed or explicitly answered and resolved, and every reviewer that ran has approved the latest commit. Fixes go to a fresh `mf-implementer`; re-run the affected reviewers after them.
