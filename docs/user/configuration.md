# Configuration

`mailferret setup` writes the config; edit it by hand only for what `setup` does not ask.

## Location

In order:

1. `--config FILE` on `setup`, `accounts list`, `auth`, `doctor` and `serve`
2. the `MAILFERRET_CONFIG` environment variable
3. `config.toml` in the platform user config directory under `mailferret` (`mailferret doctor` prints the path in use)

Unknown keys are rejected, and so is any key whose name suggests a secret (password, token, secret, api key).

## Reference

```toml
schema_version = 1            # only 1 is valid
default_account = "work"      # optional; must name an account

[accounts.work]
preset = "generic"            # see Presets
host = "imap.example.com"     # required without a preset
port = 993                    # default follows tls
tls = "implicit"              # "implicit" (993) or "starttls" (143)
login = "user@example.com"
credential_backend = "keyring" # or "command", see credentials.md
ca_file = "/path/to/ca.pem"   # optional private CA

[accounts.work.aliases]
domains = ["alias.example.com"]  # enables alias search
plus_separator = "+"
header_priority = ["Delivered-To", "X-Original-To", "To", "Cc"]
own_mta = "mx.example.com"       # optional, see Alias trust

[accounts.work.credential_command]  # only with credential_backend = "command"
get = ["/usr/bin/pass", "show", "mailferret/work"]
set = ["/usr/bin/pass", "insert", "--multiline", "--force", "mailferret/work"]
env = { PASSWORD_STORE_GPG_OPTS = "--pinentry-mode=error" }

[limits]
max_message_bytes = 1000000   # example: lower a ceiling

[presets.mine]                # your own preset
host = "imap.example.com"
tls = "implicit"
login_is_address = true
```

Account ids match `^[a-z0-9][a-z0-9_-]{0,31}$`.
With several accounts and no `default_account`, tools need the `account` argument.

`[accounts.<id>.write]` is off by default; its keys (`enabled`, `operations`, `trash_folder`, `protected_folders`, `max_messages`, `max_rename_folders`) are described in [writes](writes.md#enable-writes).

Reserved, always disabled: `[smtp]` accepts only `enabled = false`.
Sending is not implemented.

## Alias trust

Every alias a tool returns is labelled `trusted` or `claimed` by the server (a `trust` field in `list_aliases`, a note on the `alias` block of `get_message`).
Without `aliases.own_mta` every alias is `claimed`. Set it to the host name that appears after `by` in the topmost `Received` line your own mail server adds (case does not matter).
An `own_mta` containing `by` as a separate word, between dots or hyphens (such as `mx.by.example.com` or `mx-by.example.com`), makes every alias `claimed`: the topmost `Received` must contain the word `by` exactly once.
An address from `Delivered-To`, `X-Original-To` or `Envelope-To` is `trusted` only when it sits above that line and that line is the topmost `Received`; anything else is `claimed`: `To`, `Cc`, other headers, lines below it, and `Received ... for`.
If the topmost `Received` is not yours (backup MX, a pickup path, a differently named host), everything stays `claimed`.
A message whose trusted alias differs from a claimed one carries an `alias_conflict` note.
`Received ... for <address>` is read as a last fallback only; the `search` alias filter does not use it.

## Presets

A preset supplies defaults; keys on the account win.

| Id | Meaning |
|---|---|
| `generic` | Any IMAP server; the account supplies the host; `tls` defaults to `implicit` |
| `hetzner` | Hetzner managed mail; the login must be the full address |
| `mta-postfix` | Postfix that adds `X-Original-To` itself (local(8)/virtual(8) with `enable_original_recipient = yes`, or lmtp/smtp transport flag `O`): alias from `X-Original-To` (the address as given to Postfix), then `Delivered-To`, `To`, `Cc`. Other systems keep `generic`: a sender-written `X-Original-To` the system does not replace would displace the genuine `Delivered-To` (reported `claimed`, never `trusted`). The account supplies the host |
| `mta-exim` | Exim-style system: alias from `Envelope-To`, then `To`, `Cc`; the account supplies the host |

The `mta-*` presets only reorder `header_priority`; they never set `aliases.own_mta`, so every alias stays `claimed` until you set it, and an explicit `aliases.header_priority` on the account wins.
Sources: [Postfix local(8)](https://www.postfix.org/local.8.html), [Exim transport options](https://www.exim.org/exim-html-current/doc/html/spec_html/ch-generic_options_for_transports.html).

- `mta-postfix`, `own_mta`: no official statement is cited; use the host after `by` in the topmost `Received` your own server adds.
- `mta-exim`, `own_mta`: Exim's default `received_header_text` writes `by $primary_hostname` ([Exim main configuration](https://www.exim.org/exim-html-current/doc/html/spec_html/ch-main_configuration.html)), so it is your `primary_hostname` unless you changed that text.
  Exim adds `Envelope-to` only when the transport sets `envelope_to_add`; otherwise the preset falls back to `To`/`Cc` (`claimed`).

User presets live under `[presets.<name>]` with `description`, `host`, `port`, `tls`, `login_is_address`, `header_priority` and `source` (an https URL, kept as text and never fetched).
A user preset may not reuse a built-in id.

## Limits

`[limits]` can only lower a ceiling; `auth_pause_seconds` can only be raised.
Keys, defaults and ceilings are the table in [SECURITY](../SECURITY.md#5-limits-requirements).
