# Alias trace headers: trust model and Unicode folding

Status: decided by the maintainer for issue #312; implementation follows in tasks. Addresses use example.com.

## 1. Findings

| Header | Who writes it | Forgeable by the sender? |
|---|---|---|
| `To`, `Cc` | Sender | Yes. They state what the sender wants shown, not where delivery happened. |
| `Delivered-To` | Receiving MTA/MDA, prepended at delivery, one per delivery or address mapping (RFC 9228 §4) | Yes if the system adds none: a sender copy is then topmost. |
| `X-Original-To` | Postfix `local(8)` prepends it (recipient as given to Postfix); other MTAs by site config | Same as `Delivered-To`. |
| `Envelope-To` | Exim, only with `envelope_to_add`; Exim removes incoming copies by default | Stronger on Exim; elsewhere sender-writable. |
| `Received ... for <addr>` | Any MTA, optional, one path (RFC 5321 §4.4); "not used reliably" (RFC 9228 §2) | Yes below the own-MTA block. |
| `X-Forwarded-To`, `X-Original-Recipient` and similar | Ad hoc | Treat as claimed. |

Sources: RFC 5321 §4.4; RFC 5322 §3.6.7 ("strictly informational"); RFC 9228 §§2, 4, 6; Postfix local(8) (manpages.debian.org, trixie); Exim spec "Message processing" and generic transport options.

Position is the only usable signal. Trace fields are prepended, so the IMAP header block reads newest first. Fields above the topmost `Received` added by the user's own system were added by it; fields below came from earlier hops or the sender. Nothing in the message names "own", so the user must (§2). No mail authentication (SPF, DKIM, DMARC) covers a recipient claim; the receiver adds trace fields after verification.

Per-MTA convention (verified unless marked):
- Postfix: read from the official documentation in the signed Ubuntu package postfix-doc 3.8.6-1ubuntu0.1 (noble-updates; html/local.8.html, virtual.8.html, lmtp.8.html, postconf.5.html), unpacked without installing; the same pages as the cited postfix.org URLs (https://www.postfix.org/local.8.html and siblings).
  - local(8): "prepends an X-Original-To: header with the recipient address as given to Postfix, prepends an optional Delivered-To: header with the final envelope recipient address".
  - virtual(8): "prepends a Delivered-To: message header with the envelope recipient address, prepends an X-Original-To: header with the recipient address as given to Postfix".
  - `prepend_delivered_header` "(default: command, file, forward)"; `enable_original_recipient` "(default: yes)", the original recipient is stored in the X-Original-To header.
  - lmtp(8)/smtp flags D and O (Delivered-To, X-Original-To) are "available as of Postfix 3.5" and need `transport_destination_recipient_limit = 1`.
  - The default `header_priority` puts the final address first; the `mta-postfix` preset puts the as-given (alias) address first.
  - Not documented there: stripping of incoming copies, and the Received `by` host.
- Exim (verified, https://www.exim.org/exim-html-current/doc/html/spec_html/ch-generic_options_for_transports.html and ch-message_processing.html §5.6): `Envelope-to` only with the transport option `envelope_to_add` (default false), carrying the original address(es) of the incoming envelope, possibly several; incoming copies are removed by default (`envelope_to_remove`). The spec documents neither `Delivered-To` nor `X-Original-To`, so `mta-exim` omits them. Default `received_header_text` has `by $primary_hostname` (https://www.exim.org/exim-html-current/doc/html/spec_html/ch-main_configuration.html). The default `received_header_text` ends with `${if def:received_for {\n\tfor $received_for}}`; the string-expansions chapter (ch-string_expansions.html) says `$received_for` holds the address "if there is only a single recipient address in an incoming message", copied after recipient rewriting, when the Received header is built. So `for` appears only for a single recipient and only while that text is unchanged.
- Dovecot: `lmtp_hdr_delivery_address` (default `final`, the RCPT TO address) sets LMTP's `Delivered-To` and the matching `Received`.
- Hosted providers: UNVERIFIED (no official documentation found); presets for them wait for evidence.

## 2. Design (decided)

1. `Alias` gains `trust`: `trusted` or `claimed`. Optional per-account setting `aliases.own_mta` (the `by` host of the receiving MTA's `Received`). Without it every alias is `claimed`. With it, an address from `Delivered-To`, `X-Original-To` or `Envelope-To` is `trusted` only when the field sits above the topmost `Received` whose `by` equals `own_mta` (case-insensitive, A-label compare), and that `Received` is the topmost `Received` in the header block or every `Received` above it also has `by` == `own_mta`; otherwise all aliases are `claimed` (backup MX, pickup path or differently named host). This needs cross-field header order, which `resolve_alias` drops today by grouping per field name. Everything else is `claimed`: `To`, `Cc`, unknown headers, fields below the boundary, `Received for`. Never promote on a guess (fail closed).
2. Resolution order and the `search` alias filter stay as today; there is no `trusted_only` filter. Trust only labels the result.
3. `Received ... for <addr>` is parsed as a last fallback after the configured headers, always `claimed`, bounded by L-04/L-30/L-31 and the existing `format_address` cleaning. The fetch list gains `Received`; it counts against L-05. It fires only when no `header_priority` header qualifies, so A§2.6's prefilter (`header_priority` only) never finds such a message: an alias known only from `Received for` is not searchable by the alias filter (prefilter not widened; the implementation notes this in A§2.6); `get_message` still reports it as `claimed`.
4. Provider presets (data in `providers/presets.toml`, per A§4) carry `header_priority` and a `source` URL for Postfix and Exim style systems only (`mta-postfix`, `mta-exim`; the `source` host must be postfix.org or exim.org, enforced by a test). A preset never sets `own_mta` (site-specific) and never makes an alias `trusted`; the `own_mta` hints are documentation in the user guide. Hosted providers get none until verified.
5. Conflicting trusted vs. claimed values (e.g. forged `To` differs from `Delivered-To`) add a `notes` entry; nothing is guessed.
6. The alias string stays untrusted text in its envelope (A§2.4); `trust` is a server field, never mail text.

## 3. Unicode folding (decided)

- No NFKC and no UTS #46 mapping on addresses, aliases or patterns. RFC 6532 §3.1: NFC SHOULD, NFKC SHOULD NOT; UTS #46 lists deviations (ß, ς, ZWJ/ZWNJ) and confusables as spoofing risks and leaves confusables to UTS #39.
- Domains: unchanged (punycode only, NFC required, bijective; A§2.6).
- Local part: NFC checked on the local part as received, before `lower()`; a non-NFC local part is skipped, never repaired. Also skip a local part whose `lower()` adds ASCII it did not have (U+212A KELVIN SIGN, U+0130). The implementation task changes `resolver.py`'s current order. RFC 6532 is silent on local-part case, so this is a mailferret choice, not a standard.
- Mixed-script and confusable detection (UTS #39) only adds a note on the alias; it never changes matching or trust. Test: fullwidth and ligature look-alikes do not match their ASCII form; ß does not match ss; NFD local parts are skipped; U+212A (`K` KELVIN SIGN) does not match `k`.

## 4. UTS #39 data (decided)

- `confusable-homoglyphs` 3.3.1: MIT, pure Python, no dependencies; upstream archived 2024-01-02, last release 2024-01-30, Unicode data version unstated. BORDERLINE, not adopted.
- `confusables` 1.2.0: last release 2021, empty license field. FAIL.
- stdlib: no Script property or confusables data.
- Decided: generate our own tables from the Unicode data files (`Scripts.txt`, `ScriptExtensions.txt`, `confusables.txt`; Unicode license) with a dev script into a pinned data module, one Unicode version, no runtime dependency; the data module ships the Unicode License v3 notice and goes in the library-survey license column; refresh with Python/Unicode updates.

## 5. Threat notes
- T-XX alias spoofing via forged `Delivered-To`/`To`: the `claimed` default, the boundary rule. Test: forged top `Delivered-To` without a matching own-MTA `Received` reports `claimed`.
- Postfix local(8) bounces mail whose `Delivered-To` already lists the recipient: a forged `Delivered-To` equal to the real recipient bounces, one for another address passes (test fixture).
- T-XX confusable local part or domain matching an alias: no folding, NFC-only, confusable note. Tests per §3.
- Prompt injection through alias text: covered by T-04 (address text stays in the A§2.4 envelope).
- T-XX forged `Received` to fake the boundary: the matched `Received` (`by` == `own_mta`) must be the topmost `Received`, or every `Received` above it also has `by` == `own_mta`; a sender cannot place text above the receiving MTA's own field. Test: a forged `Received ... by <own_mta>` below a foreign topmost `Received` stays `claimed`.
- L-XX: `Received` fields scanned and bytes (reuse L-04/L-05/L-30 or add one); L-XX: max confusable-note scan length, set against L-04 (a resolved alias is cut by `format_address` at L-04, `max_header_value_chars`; L-31 is the address count).

## 6. Decided
1. `own_mta` per-account, optional; without it all `claimed`.
2. Parse `Received for` (claimed only) and add provider presets (Postfix/Exim style only until hosted providers are documented); no `trusted_only` filter.
3. No NFKC; UTS #39 notes from own generated tables.
4. Local part `lower()` plus NFC, non-NFC skipped.

## 7. Open
- Hosted-provider presets need official documentation first.
- A Postfix `own_mta` statement lacks an official citation.
