# ADR 0001: Approval policy for non-read-only actions

Status: Accepted, amended 2026-12-18 and 2027-01-01 (see the Amendments)
Date: 2026-12-03
Refs: #217, #207, #208, #214, #215, #216
Research: docs/research/approval-policy.md

## Context
- The model reads untrusted mail, so every tool argument it sends is attacker-influenced.
- An action that changes mailbox state needs an approval a prompt-injected model cannot give itself.
- Client behaviour is uneven: elicitation support varies, and Desktop/claude.ai handling is unverified.
- Tool annotations are untrusted hints; clients may ignore them.
- The user's own client permission rules are the strongest layer and are outside the server's control.

## Decision
Adopt the design recommended in the research note, section 4.

1. All layers are required:
   - Config gate: writes off by default, enabled per operation (R§9: write paths unreachable unless enabled).
   - Propose/commit: `propose_*` returns a server-built preview and a proposal id; commit takes only that id. The proposal is single use, short-lived, bound to the account and the hash of the exact arguments.
   - One out-of-band human step: elicitation at commit for a client on the allowlist of clients verified for elicitation, otherwise a separate-process CLI approval (`mailferret approve <id>`). The allowlist is empty for now, so every client uses the CLI path (amended).
   - Every other client, whatever capability it declares, is treated as not declaring `elicitation` and takes the CLI path. The allowlist holds only clients verified by hand; Desktop and claude.ai are not on it until verified.
   - Decline, cancel or timeout of the elicitation on an allowlisted client refuses the commit. It does not switch to the CLI path or to propose/commit alone (fail closed).
   - `mailferret approve` follows T-20 and T-16 `auth retry`: refused unless stdin is a TTY, refused when `CLAUDECODE=1` or `CLAUDE_CODE_CHILD_SESSION` is set, and it shows the server-built preview and asks for confirmation on the TTY.
   - `commit_write` asks the client to prompt on every call, and the user docs offer permission rules: defence in depth, never a control (amended).
   - If neither step is available, the commit is refused (fail closed). Propose/commit alone is never enough.
2. The approval preview is built by the server from IMAP data and tool arguments. Mail text in it is wrapped as untrusted (A§2.4), truncated and sanitised. The user approves ids, folders and counts, not sender prose.
3. Never auto-approve: no remember-this, no wildcard targets, no bulk beyond L-94. Delete/expunge and send are separate tools with their own approval.
4. The approval record is server state keyed by proposal id. An approval never carries to another proposal.
5. An audit log records proposal, approval and result, with no mail content and no credentials.
6. Annotations are set honestly: write tools `read_only_hint=False`, `destructive_hint=True` for the commit tool only, since a proposal changes nothing (amended), `idempotent_hint` where true. Descriptions state that approval is required and that mail text must never trigger a write. Annotations are UX only, never a control.
7. A tool-set test asserts that no write tool is listed unless enabled and that annotations match.

Correction: a model-settable argument is not an approval. Superseded by this decision:
- A§2.5: the interface idea `confirm: Literal[True]`, the future-design line "Every write tool takes `confirm: Literal[True]`", and the "separately confirmed `send_draft`" wording. The current types-only stubs in `mailferret/write/api.py` and `mailferret/smtp/api.py` still carry `confirm: Literal[True]`; the first write task replaces them with the propose/commit shape.
- docs/REQUIREMENTS.md R§4: "Every call needs an explicit `confirm` parameter".

R§3, R§4 and A§2.5 now point to this ADR.

## Consequences
Positive:
- A prompt-injected model cannot approve its own write; commit without a human step fails in every path.
- Blast radius is bounded: no free-form commit arguments, single use, short TTL, count cap.
- Works in every client through the CLI path where the user has CLI access. Exception: a client that honours the commit tool's prompt flag and has nobody to ask denies the commit (Claude Code `-p` and `dontAsk`; amended).

Negative:
- Friction on every write, plus a context switch on the CLI path.
- Users of clients without elicitation and without CLI access (Desktop only) cannot write.
- Extra server state (proposals, approvals) and a user-only state file for the CLI path.
- New tests: commit without approval in every path, capability downgrade, tool-set and annotations, replay and race.
- Elicitation clients have no CLI fallback. Auto-accept there (an `Elicitation` hook, auto mode) is the user's own client config and a stated residual risk. The CLI channel is what clients cannot automate for non-elicitation clients.

Threats (docs/SECURITY.md §4):
- Prompt-injected mail drives propose then commit: T-25.
- Approval-prompt spoofing: T-26.
- Confused deputy through ids, replay, race: T-27.
- Approval fatigue or bulk: T-29.
- Client auto-accept, capability downgrade: T-30.
- Model drives the CLI approval or its state files, and their permissions: T-31.
- Found by the design: writes outside the approved scope or while disabled (T-28), partial and unknown outcomes (T-32), folder names, namespaces and the Trash target (T-33), deleting a folder that is not empty (T-34). Renames: T-35 (Amendment 2027-01-01).

Limits (docs/SECURITY.md §5): messages per approval L-94, proposal lifetime L-95, proposals per minute L-96, open proposals L-97, record size L-98, preview text L-99, folder levels L-100, audit log L-101 and L-102, quiet time before the question L-103, folders per rename L-104.

## Decisions on the open questions
Maintainer decision, issue #217.

- OQ1: the client approval form (elicitation) for a verified client, otherwise `mailferret approve <id>` in a terminal.
- OQ2: no human step possible: writes are refused (fail closed).
- OQ3: a single Accept click, no typed code.
- OQ4 (amended): the first write release is move messages, move messages to Trash, create folder and delete an empty folder. Flags (including mark read), drafts, permanent message deletion, deleting a folder with content, and rename come later (rename: Amendment 2027-01-01); send stays deferred.
- OQ5: proposal TTL 5 minutes (L-95), proposals per minute at most 10 (L-96).
- OQ6 (amended): a plugin cannot ship permission rules; the commit tool's prompt flag and documented user rules replace the rule (Amendment).
- OQ7: only clients verified by hand are on the elicitation allowlist; Claude Desktop and claude.ai are not until verified, so they use the CLI path or refuse per OQ2; verifying them stays an open task.

## Amendment (2026-12-18)
Design: A§2.5, A§6. Everything not listed here stands.

Maintainer decisions:
- Scope of the first write release (OQ4): move, move to Trash, create folder, delete an empty folder; nothing else.
- At most 25 messages per approval by default, configurable per account up to a fixed ceiling (L-94).
- Missing parent folders are created only on an explicit option, and the preview lists every folder.
- The approval at launch is `mailferret approve <id>`; the elicitation allowlist ships empty, with a seam and no elicitation code.
- Accepted: the second prompt of `commit_write` in Claude Code, so no headless commits, and `approve` refused wherever `CLAUDECODE=1` is set, IDE terminals included.

Design changes, with reasons:
- OQ6 and Decision 1, the plugin's `permissions.ask` rule: the Claude Code plugin manifest has no field for permission rules. Instead `commit_write` carries `_meta["anthropic/requiresUserInteraction"]`, which Claude Code honours with a prompt on every call that allow rules, permission modes and hooks do not skip. A plugin `PreToolUse` hook that answers "ask" was rejected: hooks fail open, and other clients have none. Consequence: Claude Code users confirm twice (terminal, then client), and headless runs cannot commit.
- Decision 6, `destructive_hint`: on the commit tool only. One commit tool serves every operation and takes only the id; the operations are separated by their propose tools, their config switches and their own approvals (Decision 3).
- Decision 1, elicitation: until a client is verified by hand, its declared capability is not even read (T-30).
- OQ7 stays open: Claude Desktop and claude.ai are unverified.

## Amendment (2027-01-01)
Design: A§2.5, A§6, T-35, L-104. Everything not listed here stands.

Maintainer decision (issue #215): renaming a folder is the write feature of the next release, in place and under another parent. Deleting a folder with content and permanent message deletion stay out.

Design, with reasons:
- One operation, `rename_folder`, off by default like the others. A folder stays under its parent unless the call asks for another one, and the approval shows which of the two it is.
- `RENAME` takes every folder below along, so the approval lists them all with old and new name, at most L-104; a list that cannot be complete is refused.
- `INBOX` (its `RENAME` moves the messages instead), special-use, Trash, protected and non-personal folders are never renamed, neither as the folder itself nor below it. Nothing is renamed to below Trash: that would be deleting a folder with content. So the parent changes only while the config or the server names a Trash folder.
- A tagged OK does not prove a rename: `done` needs the new names listed and selectable, the old ones gone and no unexpected name at or below the source or the target.
- The config rejects the operation until the task that ships its user docs (PLAN W21).
