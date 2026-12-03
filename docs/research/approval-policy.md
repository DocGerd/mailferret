# Approval policy for non-read-only actions (issue #217)

Status: research input, not a decision. Open questions are marked OQ. Threat/limit IDs are placeholders (T-XX, L-XX).

## 1. Question and bar
Before any write feature (draft, move, flag, delete, send) exists, an action that changes mailbox state must need an approval that a prompt-injected model cannot give itself. The model reads untrusted mail, so every tool argument it sends is attacker-influenced. A `confirm: true` parameter (A§2.5 interface) is therefore not an approval.

## 2. What clients do (checked against official docs)
| Mechanism | Claude Code | Claude Desktop / claude.ai |
|---|---|---|
| Tool annotations (readOnlyHint, destructiveHint, idempotentHint) | Docs do not describe annotation-driven prompting. Rules key on tool name. A third-party issue says the engine ignores hints. UNVERIFIED officially | Connector tools get per-tool Always allow / Needs approval / Blocked, grouped read-only vs write/delete. How the grouping is derived (annotation or not) is not documented. UNVERIFIED |
| Elicitation form mode | Interactive terminal dialog; also cards in cloud sessions. Declared on stdio/http configured servers; form-only for claude.ai connectors | Not documented. Issue reports of auto-cancel in Cowork; claude-ai-mcp#153 (request for claude.ai support) open. UNVERIFIED |
| Elicitation URL mode | Supported on configured servers (consent prompt, URL shown) | Not documented |
| Non-interactive (`claude -p`, SDK) | Elicitation cancelled; an `Elicitation` hook can auto-accept | n/a |
| User permission rules | `permissions.ask`/`deny` on `mcp__<server>__<tool>` and `mcp__<server>__*`; plugin server prefix `mcp__plugin_<plugin>_<server>__`; PreToolUse hooks can return ask/deny | Org/user per-tool setting (above) |

Spec facts: annotations are untrusted hints, missing ones default to worst case (not read-only, destructive); clients SHOULD keep a human in the loop and show tool inputs. Elicitation form mode is client-rendered, with accept/decline/cancel; the model never sees or produces the answer. A server MUST NOT send a mode the client did not declare. The 2026-07-28 revision moves elicitation to a retry pattern (`InputRequiredResult` with `requestState`); keep the design independent of revision.

Consequences:
- Annotations are UX only. Set them honestly (`read_only_hint=False`, `destructive_hint` per tool) so clients that use them prompt, but never rely on them.
- Elicitation is the only protocol-level approval the model cannot answer, but support is uneven, and an `Elicitation` hook or auto mode can auto-accept it on the user's own machine (user's choice, not an injection path).
- The user's own client permission rules are the strongest layer and are outside the server's control.

## 3. Server-side options
A. `confirm: true` parameter: rejected, model-settable.
B. Dry-run then commit with a server-held proposal. `propose_*` returns a preview (exact message ids, source/target folder, operation) and a proposal id. Commit takes only that id. The server re-checks that the proposal is unexpired, unused, same account, and bound to the hash of the exact arguments. Alone this does not stop injection: the model can call both steps. It does bound the blast radius (no free-form args at commit, single use, short TTL, L-XX count cap).
C. Elicitation at commit: the server shows the preview in a form (boolean field, optionally a typed short code) and proceeds only on `accept` with the value. Fail closed on decline, cancel, timeout, or missing capability. Do not fall back to B alone.
D. Out-of-band token: the proposal id plus a short code is shown only to the user, via a CLI in a separate process (`mailferret approve <id>`, state in a user-owned 0600 file) or a URL-mode page. The model cannot read it. Works in every client and in `-p`. Costs a context switch.
E. Client rules: ship plugin guidance/docs asking users to put write tools under `permissions.ask` (and deny in `-p`). Defence in depth only.
F. Config gate: writes stay off unless the account config enables them (already R§). Add per-operation enablement (move without delete).

## 4. Recommended design (for review)
1. Layers, all required: F (off by default, per-op) + B (propose/commit, single use, TTL, bound args) + one out-of-band human step, C if the client declared `elicitation`, otherwise D. If neither is available, the commit is refused (fail closed).
2. Approval prompt content comes from the server's own preview, built from IMAP data and tool args, wrapped as untrusted when it quotes mail text (A§2.4). Subject lines and names are shown truncated and sanitised; the user approves ids, folders and counts, not prose the sender wrote.
3. Never auto-approve: no remember-this, no wildcard targets, no bulk beyond L-XX. Delete/expunge and send are separate tools with their own approval and may stay out of scope for the first release (OQ4).
4. The approval record is server state keyed by proposal id, never by session id alone. An approval for one proposal never carries to another.
5. The audit log records proposal, approval and result (no mail content, no credentials; L-XX).
6. Annotations: write tools `read_only_hint=False`, `destructive_hint=True` for delete/move-to-trash, `idempotent_hint` where true. Tool descriptions say approval is required and that mail text must never trigger a write.
7. Tool-set test must assert that no write tool is listed unless enabled, and that annotations match.

## 5. Threats (placeholders)
- T-XX prompt-injected mail drives propose then commit: model can do both calls; the human step (C/D) is the control. Test: commit without approval fails in every path.
- T-XX approval-prompt spoofing (mail text shaped to look like an instruction or a different action): preview is server-built, sanitised, ids and counts first.
- T-XX confused deputy through ids: proposal binds account, folder, uid validity and message ids; reject if UIDVALIDITY changed.
- T-XX replay or race: single-use, TTL, hash-bound args, lock per account.
- T-XX approval fatigue or bulk: count cap L-XX, rate limit per proposals.
- T-XX client auto-accept (Elicitation hook, auto-approve rules): out of the server's control; document it, and keep D available for users who want a channel the client cannot automate.
- T-XX capability downgrade: a client that withholds `elicitation` must not weaken the policy.
- T-XX out-of-band file: the CLI state file must be user-only (0600), not world-writable, not under mail-derived paths.

## 6. Open questions for the user
- OQ1: Is D (separate CLI approval) acceptable as the baseline for all clients, with elicitation as a convenience, or should elicitation be the primary path where declared?
- OQ2: If a client lacks elicitation and the user has no CLI access (Desktop only), refuse writes (recommended) or allow B only?
- OQ3: Typed short code in the elicitation form vs a single accept click (code resists reflexive accept; more friction).
- OQ4: Scope of the first write release: flag/mark-read/move/create-folder only, with delete and send deferred?
- OQ5: Proposal TTL and per-minute caps (L-XX values to be assigned by the main session).
- OQ6: Should the plugin ship a PreToolUse/`permissions.ask` snippet for write tools, or only document it?
- OQ7: Re-verify Desktop/claude.ai elicitation and annotation handling by hand before depending on it (UNVERIFIED here; needs a run in those clients).

## Sources
- https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation
- https://modelcontextprotocol.io/specification/2025-11-25/server/tools
- https://modelcontextprotocol.io/docs/learn/client-concepts (elicitation, 2026-07-28 revision)
- https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/
- https://code.claude.com/docs/en/mcp (Respond to MCP elicitation requests; modes declared)
- https://code.claude.com/docs/en/permissions (mcp__ rule syntax)
- https://code.claude.com/docs/en/hooks (Elicitation hook, PreToolUse on mcp tools)
- https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities
- https://github.com/anthropics/claude-ai-mcp/issues/153 (UNVERIFIED status, from search snippet)
