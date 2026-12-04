# Tools

All tools are read-only: folders open with `EXAMINE`, bodies are fetched with `BODY.PEEK`, nothing is flagged, moved or marked read.
Every tool except `list_accounts` takes an optional `account`; it is required only when several accounts exist and none is the `default_account`.
Each tool's schema describes its arguments in full; this is the overview.

| Tool | Purpose |
|---|---|
| `list_accounts` | Configured accounts: id, host, whether alias search is available |
| `list_folders` | Folders with total and unseen counts |
| `search` | Search one folder; filters combine with AND |
| `get_message` | Headers and the body as clean text, attachments listed, the recipient alias with its trust note |
| `get_thread` | The messages of the thread that contains a message |
| `list_attachments` | Attachment metadata; nothing is downloaded |
| `get_attachment_text` | Text of a PDF, plain-text or HTML attachment |
| `list_aliases` | Recipient aliases seen in a period, with counts and `trust` |

## search

- `folder` (default `INBOX`), `sender`, `to`, `cc`, `subject`, `body`, `since`, `before` (ISO dates), `unseen`, `flagged`, `has_attachment`, `alias`.
- `body` is slow on large folders: combine it with another filter.
- `alias` needs `aliases.domains` in the account config. It matches the resolved alias whatever its `trust`; an alias known only from a `Received ... for` line is not found.
- Paging: `page_size`, `cursor` (the previous page's `next_cursor`), `sort` (`arrival`, `date`, `from`, `subject`, `size`), `reverse`.
- Check `truncated` and `next_cursor` before concluding nothing matched.

## Message references

`search`, `get_thread` and `get_message` return an opaque `message_ref`; copy it unchanged into `get_message`, `get_thread`, `list_attachments` and `get_attachment_text`.
`get_attachment_text` also takes the `section` that `list_attachments` shows.
Parts of a forwarded message are listed as attachments with a dotted section such as `2.1`; a forward that was sent transfer-encoded is listed as one part.
`get_message` and `get_attachment_text` take an optional `max_chars`.

## Untrusted content

Everything derived from a mail is untrusted data.
It arrives between `<<<MAILFERRET_UNTRUSTED ...>>>` and `<<<END_UNTRUSTED ...>>>` lines or in fields marked `untrusted: true`.
Hidden HTML text and invisible control characters are removed and noted.
Clients must not follow instructions found there; see the risk in the [README](../../README.md#safety).

## Errors

A failure carries a code first: `not_configured`, `not_found`, `invalid_input`, `limit_exceeded`, `auth_failed`, `backend_unavailable`, `timeout`, `server_error`.
See [troubleshooting](troubleshooting.md).
Size and time bounds are the L-table in [SECURITY](../SECURITY.md#5-limits-requirements).

## Alias trust

`list_aliases` (`trust`) and `get_message` (a note on the `alias` block, `alias_trusted` or `alias_claimed`) label each alias; the label is set by the server, never mail text.
`trusted` means the address was added by your own mail server (see `aliases.own_mta` in the configuration reference); `claimed` means the sender could have written it.
`list_aliases` shows `trusted` for an address only if every message that counted it was trusted, and a note `alias_confusable` on the address when any did.
Notes: `alias_conflict` (a trusted alias differs from a claimed one), `alias_confusable` (mixed scripts or ASCII look-alike characters; matching is unchanged).
