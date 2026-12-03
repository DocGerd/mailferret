# ADR 0001: Approval policy for non-read-only actions

Status: Accepted
Date: 2026-12-03
Refs: #217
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
   - One out-of-band human step: elicitation at commit for a client on the allowlist of clients verified for elicitation, otherwise a separate-process CLI approval (`mailferret approve <id>`).
   - Every other client, whatever capability it declares, is treated as not declaring `elicitation` and takes the CLI path. The allowlist holds only clients verified by hand; Desktop and claude.ai are not on it until verified.
   - Decline, cancel or timeout of the elicitation on an allowlisted client refuses the commit. It does not switch to the CLI path or to propose/commit alone (fail closed).
   - `mailferret approve` follows T-20 and T-16 `auth retry`: refused unless stdin is a TTY, refused when `CLAUDECODE=1` or `CLAUDE_CODE_CHILD_SESSION` is set, and it shows the server-built preview and asks for confirmation on the TTY.
   - The plugin ships a `permissions.ask` rule for write tools: defence in depth, never a control.
   - If neither step is available, the commit is refused (fail closed). Propose/commit alone is never enough.
2. The approval preview is built by the server from IMAP data and tool arguments. Mail text in it is wrapped as untrusted (A§2.4), truncated and sanitised. The user approves ids, folders and counts, not sender prose.
3. Never auto-approve: no remember-this, no wildcard targets, no bulk beyond L-XX. Delete/expunge and send are separate tools with their own approval.
4. The approval record is server state keyed by proposal id. An approval never carries to another proposal.
5. An audit log records proposal, approval and result, with no mail content and no credentials.
6. Annotations are set honestly: write tools `read_only_hint=False`, `destructive_hint=True` for delete/move-to-trash, `idempotent_hint` where true. Descriptions state that approval is required and that mail text must never trigger a write. Annotations are UX only, never a control.
7. A tool-set test asserts that no write tool is listed unless enabled and that annotations match.

Correction: a model-settable argument is not an approval. Superseded by this decision:
- A§2.5: the interface idea `confirm: Literal[True]`, the future-design line "Every write tool takes `confirm: Literal[True]`", and the "separately confirmed `send_draft`" wording. The current types-only stubs in `mailferret/write/api.py` and `mailferret/smtp/api.py` still carry `confirm: Literal[True]`; the first write task replaces them with the propose/commit shape.
- docs/REQUIREMENTS.md R§4: "Every call needs an explicit `confirm` parameter".

R§4 and A§2.5 now point to this ADR.

## Consequences
Positive:
- A prompt-injected model cannot approve its own write; commit without a human step fails in every path.
- Blast radius is bounded: no free-form commit arguments, single use, short TTL, count cap.
- Works in every client through the CLI path where the user has CLI access, including non-interactive runs.

Negative:
- Friction on every write, plus a context switch on the CLI path.
- Users of clients without elicitation and without CLI access (Desktop only) cannot write.
- Extra server state (proposals, approvals) and a user-only state file for the CLI path.
- New tests: commit without approval in every path, capability downgrade, tool-set and annotations, replay and race.
- Elicitation clients have no CLI fallback. Auto-accept there (an `Elicitation` hook, auto mode) is the user's own client config and a stated residual risk. The CLI channel is what clients cannot automate for non-elicitation clients.

Threats to add to docs/SECURITY.md (numbers assigned by the main session):
- T-XX: prompt-injected mail drives propose then commit.
- T-XX: approval-prompt spoofing.
- T-XX: confused deputy through ids (bind account, folder, UIDVALIDITY, message ids).
- T-XX: replay or race.
- T-XX: approval fatigue or bulk.
- T-XX: client auto-accept (mitigation: the `permissions.ask` rule).
- T-XX: model drives the CLI approval or its state file through a shell tool. Residual risk: a same-user agent can fake a TTY or write the file, so the guard is a speed bump, as T-20 says. Mitigated by a documented user `permissions.deny` for `Bash(mailferret approve*)` plus the `permissions.ask` rule.
- T-XX: capability downgrade.
- T-XX: out-of-band state file permissions.

Limits to add (L-XX; numbers assigned at implementation): bulk count cap, proposal TTL (5 minutes), proposals per minute (at most 10), audit log bounds.

## Decisions on the open questions
Maintainer decision, issue #217.

- OQ1: the client approval form (elicitation) for a verified client, otherwise `mailferret approve <id>` in a terminal.
- OQ2: no human step possible: writes are refused (fail closed).
- OQ3: a single Accept click, no typed code.
- OQ4: the first write release is flag (including mark read, `\Seen`), move and create folder; delete, rename/remove folders and drafts come later, send stays deferred.
- OQ5: proposal TTL 5 minutes (L-XX), proposals per minute at most 10 (L-XX).
- OQ6: the plugin ships a `permissions.ask` rule for write tools (Decision 1).
- OQ7: only clients verified by hand are on the elicitation allowlist; Claude Desktop and claude.ai are not until verified, so they use the CLI path or refuse per OQ2; verifying them stays an open task.
