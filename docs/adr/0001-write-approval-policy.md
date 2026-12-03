# ADR 0001: Approval policy for non-read-only actions

Status: Proposed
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
   - One out-of-band human step: elicitation at commit if the client declared `elicitation`, otherwise a separate-process CLI approval (`mailferret approve <id>`).
   - Decline, cancel or timeout of the elicitation refuses the commit. A refused elicitation does not switch to the CLI path or to propose/commit alone (fail closed). The CLI path is used only when the client did not declare `elicitation`.
   - If neither step is available, the commit is refused (fail closed). Propose/commit alone is never enough.
   - The elicitation-first ordering is provisional until OQ1 is decided.
2. The approval preview is built by the server from IMAP data and tool arguments. Mail text in it is wrapped as untrusted (A§2.4), truncated and sanitised. The user approves ids, folders and counts, not sender prose.
3. Never auto-approve: no remember-this, no wildcard targets, no bulk beyond L-XX. Delete/expunge and send are separate tools with their own approval.
4. The approval record is server state keyed by proposal id. An approval never carries to another proposal.
5. An audit log records proposal, approval and result, with no mail content and no credentials.
6. Annotations are set honestly: write tools `read_only_hint=False`, `destructive_hint=True` for delete/move-to-trash, `idempotent_hint` where true. Descriptions state that approval is required and that mail text must never trigger a write. Annotations are UX only, never a control.
7. A tool-set test asserts that no write tool is listed unless enabled and that annotations match.

Correction: a model-settable argument is not an approval. Superseded by this decision:
- A§2.5: the interface idea `confirm: Literal[True]`, the future-design line "Every write tool takes `confirm: Literal[True]`", and the "separately confirmed `send_draft`" wording.
- docs/REQUIREMENTS.md R§4: "Every call needs an explicit `confirm` parameter".

Neither is edited by this ADR; R§4 and A§2.5 are aligned when the ADR is accepted.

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
- Client auto-accept (an `Elicitation` hook, auto-approve rules) is outside the server's control; this is documented, and the CLI path stays available for users who want a channel the client cannot automate.

Threats to add to docs/SECURITY.md (numbers assigned by the main session):
- T-XX: prompt-injected mail drives propose then commit.
- T-XX: approval-prompt spoofing.
- T-XX: confused deputy through ids (bind account, folder, UIDVALIDITY, message ids).
- T-XX: replay or race.
- T-XX: approval fatigue or bulk.
- T-XX: client auto-accept.
- T-XX: capability downgrade.
- T-XX: out-of-band state file permissions.

Limits to add (L-XX): bulk count cap, proposal TTL, proposals per minute, audit log bounds.

## Open questions
- OQ1: Is the CLI approval the baseline for all clients, with elicitation as a convenience, or should elicitation be the primary path where declared?
- OQ2: If a client lacks elicitation and the user has no CLI access (Desktop only), refuse writes (recommended) or allow propose/commit alone?
- OQ3: Typed short code in the elicitation form, or a single accept click (the code resists reflexive accept; more friction)?
- OQ4: Scope of the first write release: flag, mark-read, move and create-folder only, with delete and send deferred?
- OQ5: Proposal TTL and per-minute caps (L-XX values assigned by the main session).
- OQ6: Should the plugin ship a PreToolUse or `permissions.ask` snippet for write tools, or only document it?
- OQ7: Re-verify Desktop/claude.ai elicitation and annotation handling by hand before depending on it (UNVERIFIED; needs a run in those clients).
