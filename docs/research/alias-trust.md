# Alias trace headers: trust model and Unicode folding

Status: decided by the maintainer for issue #312; implementation follows in tasks. Addresses use example.com.

## 1. Findings

| Header | Who writes it | Forgeable by the sender? |
|---|---|---|
| `To`, `Cc` | Sender | Yes. They state what the sender wants shown, not where delivery happened. |
| `Delivered-To` | Receiving MTA/MDA, prepended at delivery, one per hop (RFC 9228 §4) | Yes if the system adds none: a sender copy is then topmost. |
| `X-Original-To` | Postfix `local(8)` prepends it (recipient as given to Postfix); other MTAs by site config | Same as `Delivered-To`. |
| `Envelope-To` | Exim, only with `envelope_to_add`; Exim removes incoming copies by default | Stronger on Exim; elsewhere sender-writable. |
| `Received ... for <addr>` | Any MTA, optional, one path (RFC 5321 §4.4); "not used reliably" (RFC 9228 §1) | Yes below the own-MTA block. |
| `X-Forwarded-To`, `X-Original-Recipient` and similar | Ad hoc | Treat as claimed. |

Sources: RFC 5321 §4.4; RFC 5322 §3.6.7 ("strictly informational"); RFC 9228 §§1, 4, 6; Postfix local(8) (manpages.debian.org, trixie); Exim spec "Message processing" and generic transport options.

Position is the only usable signal. Trace fields are prepended, so the IMAP header block reads newest first. Fields above the topmost `Received` added by the user's own system were added by it; fields below came from earlier hops or the sender. Nothing in the message names "own", so the user must (§2). No mail authentication (SPF, DKIM, DMARC) covers a recipient claim; the receiver adds trace fields after verification.

Per-MTA convention (verified unless marked):
- Postfix: `X-Original-To` always (local delivery), `Delivered-To` per `prepend_delivered_header` (default command, file, forward), `Return-Path`. No documented stripping of incoming copies. `enable_original_recipient` default yes.
- Exim: `Envelope-to`/`Return-path`/`Delivery-date` only with the transport options; incoming copies stripped by default. Received `for` behaviour: UNVERIFIED.
- Dovecot: `lda_original_recipient_header` (since 2.0.3) reads the original recipient from a header; what Dovecot writes into `Delivered-To` on LMTP: UNVERIFIED.
- Hosted providers: UNVERIFIED (no official documentation found); presets for them wait for evidence.

## 2. Design (decided)

1. `Alias` gains `trust`: `trusted` or `claimed`. Optional per-account setting `aliases.own_mta` (the `by` host of the receiving MTA's `Received`). Without it every alias is `claimed`. With it, an address from `Delivered-To`, `X-Original-To` or `Envelope-To` is `trusted` only when the field sits above the topmost `Received` whose `by` equals `own_mta` (case-insensitive, A-label compare). Everything else is `claimed`: `To`, `Cc`, unknown headers, fields below the boundary, `Received for`. Never promote on a guess (fail closed).
2. Resolution order and the `search` alias filter stay as today; there is no `trusted_only` filter. Trust only labels the result.
3. `Received ... for <addr>` is parsed as a last fallback after the configured headers, always `claimed`, bounded by L-04/L-30/L-31 and the existing `format_address` cleaning. The fetch list gains `Received`; it counts against L-05.
4. Provider presets (data in `providers/presets.toml`, per A§4) may carry `own_mta` hints and `header_priority` for Postfix and Exim style systems only; a preset entry needs a cited official source. Hosted providers get none until verified.
5. Conflicting trusted vs. claimed values (e.g. forged `To` differs from `Delivered-To`) add a `notes` entry; nothing is guessed.
6. The alias string stays untrusted text in its envelope (A§2.4); `trust` is a server field, never mail text.

## 3. Unicode folding (decided)

- No NFKC and no UTS #46 mapping on addresses, aliases or patterns. RFC 6532 §3.1: NFC SHOULD, NFKC SHOULD NOT; UTS #46 lists deviations (ß, ς, ZWJ/ZWNJ) and confusables as spoofing risks and leaves confusables to UTS #39.
- Domains: unchanged (punycode only, NFC required, bijective; A§2.6).
- Local part: `lower()` plus a required NFC form; a non-NFC local part is skipped, never repaired (same policy as `resolver.py`). RFC 6532 is silent on local-part case, so this is a mailferret choice, not a standard.
- Mixed-script and confusable detection (UTS #39) only adds a note on the alias; it never changes matching or trust. Test: fullwidth and ligature look-alikes do not match their ASCII form; ß does not match ss; NFD local parts are skipped.

## 4. UTS #39 data (decided)

- `confusable-homoglyphs` 3.3.1: MIT, pure Python, no dependencies; upstream archived 2024-01-02, last release 2024-01-30, Unicode data version unstated. BORDERLINE, not adopted.
- `confusables` 1.2.0: last release 2021, empty license field. FAIL.
- stdlib: no Script property or confusables data.
- Decided: generate our own tables from the Unicode data files (`Scripts.txt`, `ScriptExtensions.txt`, `confusables.txt`; Unicode license) with a dev script into a pinned data module, one Unicode version, no runtime dependency; refresh with Python/Unicode updates.

## 5. Threat notes
- T-XX alias spoofing via forged `Delivered-To`/`To`: the `claimed` default, the boundary rule. Test: forged top `Delivered-To` without a matching own-MTA `Received` reports `claimed`.
- T-XX confusable local part or domain matching an alias: no folding, NFC-only, confusable note. Tests per §3.
- T-XX prompt injection through alias text: alias stays inside delimiters (A§2.4).
- T-XX forged `Received` to fake the boundary: only the topmost `Received` whose `by` equals `own_mta` counts; a sender cannot place text above the receiving MTA's own field.
- L-XX: `Received` fields scanned and bytes (reuse L-04/L-05/L-30 or add one); L-XX: max confusable-note scan length (alias already bounded by L-23/L-31).

## 6. Decided
1. `own_mta` per-account, optional; without it all `claimed`.
2. Parse `Received for` (claimed only) and add provider presets (Postfix/Exim style only until hosted providers are documented); no `trusted_only` filter.
3. No NFKC; UTS #39 notes from own generated tables.
4. Local part `lower()` plus NFC, non-NFC skipped.

## 7. Open
- Hosted-provider presets need official documentation first.
