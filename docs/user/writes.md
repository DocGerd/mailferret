# Writes

mailferret is read-only by default.
You can enable four changes per account: move messages, move messages to Trash, create a folder, delete an empty folder.
Nothing else can be changed: no flags, no drafts, no sending, no permanent deletion of messages, no renaming.
Read [the risks](#risks) before you enable any of them.

Every change takes three steps:

1. The assistant proposes it. Nothing in the mailbox changes.
2. You approve it in a terminal with `mailferret approve <id>`.
3. The assistant commits it, once.

## Enable writes

Edit the [config file](configuration.md):

```toml
[accounts.work.write]
enabled = true                  # default false
operations = ["move", "trash"]  # default none; also "create_folder", "delete_folder"
trash_folder = "Trash"          # optional
protected_folders = ["Archive"] # default none
max_messages = 25               # default 25, from 1 to 100
```

- `enabled = true` needs at least one operation. `enabled = false` switches all writes off.
- `max_messages` is the most messages one move or trash may hold. A longer list is refused, not split. No tool argument can raise it.
- `trash_folder` names the Trash folder. Without it, the server must mark exactly one folder as Trash. It cannot be `INBOX` or also protected.
- `protected_folders` are folders that no write may touch, together with everything below them.
- Write folder names as `list_folders` shows them. A name with control or format characters (such as zero-width or text-direction characters) makes the config fail to load.

Restart the client afterwards: the server reads this section only when it starts.
`mailferret doctor` shows what is enabled for each account.

### Check folder names carefully

Both keys compare names exactly.
Another letter case, another Unicode form (for example decomposed accents) or a trailing delimiter does not match.
Only a leading `INBOX` matches in any case.

- A `protected_folders` entry that matches no folder protects nothing. The only sign is the note `protected_folder_missing` on proposals.
- A `trash_folder` that matches no folder gives no note. A trash proposal is then refused, but move and delete do not treat your real Trash folder as Trash unless the server marks it so.

## Folder rules

These apply when you propose and again when you commit.

| Folder | Allowed |
|---|---|
| `INBOX` | Everything except deleting it |
| The Trash folder itself | Only `move` out of it and `trash` into it |
| Sent, Drafts, Junk, Archive (as marked by the server) | Everything except deleting it |
| Virtual views (all, flagged, important) | Nothing |
| Protected, or below a protected folder | Nothing |
| Shared or other users' folders | Nothing |
| Folders that cannot be opened | Nothing |

A folder below Trash is not the Trash folder: unless another rule forbids it, `move` can put messages there.
Your server's Trash cleanup may delete mail in it too.

If the server does not say which folders are shared or special, mailferret cannot tell; list them in `protected_folders`.

## Approve a change

A proposal answers with a `proposal_id`, a preview and `expires_in_seconds`.
In your own terminal run:

```console
$ uvx mailferret approve <id>
```

(`mailferret approve <id>` if installed as a tool.)

It shows the operation, account, folders, count and details, then asks `[y/N]`.
The default is no.
Read the folders and the count before you answer.
Running it again before the commit replaces your answer, so you can withdraw an approval.
Then tell the assistant to commit.
A restart of the server drops all proposals.

`approve` refuses:

- where `CLAUDECODE=1` or `CLAUDE_CODE_CHILD_SESSION` is set, which includes IDE terminals opened by Claude Code;
- when its input or output is not the same terminal, for example redirected output;
- when input arrives just before the question appears. Text typed or pasted earlier is discarded. Answer only after you see the question;
- an expired proposal, or a terminal that is too narrow.

If the proposal expires while you are reading, your answer still prints `approved`, and the commit then refuses.

### Where `approve` looks

Proposals and decisions are files in the `approvals` directory inside the mailferret data directory of the machine that runs the server.
`approve` must see the same directory.
`mailferret doctor` prints it.

- Server in WSL (for example `register claude-desktop` from WSL): run `approve` inside that WSL distribution.
- Server on Windows (for example the Desktop plugin): run `approve` in a Windows terminal, not in WSL.
- A packaged (MSIX) Claude Desktop may redirect the data directory.
- A different `XDG_DATA_HOME` for the server and the terminal gives two directories.

`no such proposal in <directory>` means the server used another directory, or the proposal is gone.

## Client permissions

`commit_write` asks the client to show its own prompt on every call (`_meta["anthropic/requiresUserInteraction"]`).
In Claude Code you then confirm twice, and a run with nobody to answer (`claude -p`, `dontAsk`) is meant to be denied.
Other clients may ignore the request.
The terminal approval is the control; no client setting replaces it.

Never allow or auto-approve `commit_write`, and do not use a rule that allows every mailferret tool.
In other clients, keep it set to ask every time.

The tools are `mcp__mailferret__<tool>` with a manual registration and `mcp__plugin_mailferret_mailferret__<tool>` with the plugin.
The write tools are `propose_move_messages`, `propose_trash_messages`, `propose_create_folder`, `propose_delete_folder` and `commit_write`.

Optional rules for Claude Code `settings.json`:

```json
{
  "permissions": {
    "ask": [
      "mcp__mailferret__commit_write",
      "mcp__plugin_mailferret_mailferret__commit_write"
    ],
    "deny": [
      "Bash(mailferret approve*)",
      "Bash(uvx mailferret approve*)",
      "PowerShell(mailferret approve*)",
      "PowerShell(uvx mailferret approve*)",
      "Edit(~/.local/share/mailferret/approvals/**)"
    ]
  }
}
```

- The `Edit` path is the Linux default. Use the directory that `mailferret doctor` prints.
- Add a write tool to `deny` wherever you do not want it used at all.
- The deny rules match command text and paths only. Another spelling gets past them.

The plugin's `mail-reader` agent has no write tools.
The plugin has write tools only if the release it pins has them.

## Move messages

`propose_move_messages` takes `message_refs`, `target_folder` and optionally `account`.

- All refs must be from one account and folder, each named once, at most `max_messages`.
- The server needs `MOVE` or `UIDPLUS`, else the proposal is refused. Without `MOVE`, mailferret copies, marks the originals `\Deleted` and expunges only those.
- If a message, a folder or the method changed before the commit, the commit answers `state_changed` and writes nothing.
- A server that confirms a move without saying where the copies are is reported `moved`, even if another client removed a message just before.

## Move to Trash

`propose_trash_messages` takes `message_refs` and optionally `account`.
It moves like `move`, into the Trash folder.

- The preview says whether the folder came from your config (`config`) or the server (`server`).
- A configured `trash_folder` wins over a folder the server marks as Trash. No tool then moves messages into that marked folder.
- Messages already in the chosen Trash folder answer `invalid_input`. Messages in another Trash folder are `refused`.
- A change before the commit answers `state_changed`, except when the server no longer names one Trash folder: that answers `refused`.
- Your server may delete mail in Trash on its own schedule.

## Create a folder

`propose_create_folder` takes `path`, `create_parents` (default false) and optionally `account`.
`path` lists the folder names level by level, for example `["Projects", "Garden"]`.

- Missing parents are created only with `create_parents`, and the preview lists every folder.
- At most 10 levels.
- A name is refused, never adjusted: empty, `.`, `..`, starting with `~`, surrounding spaces, the server's delimiter, `*`, `%`, `"`, `\`, invisible or control characters, not in composed (NFC) form, or a first name starting with `#`.
- A name or parent that looks like an existing folder (for example only another case) is refused.
- Nothing is created below any Trash folder.
- Some servers keep all personal folders inside one folder. If that folder is not `INBOX` and the server does not list it, every new folder is refused.
- A parent removed by someone else just before the commit may be recreated by the server.

Folder states after the commit: `created`, `not_created`, `unknown`.
Notes: `subscribe_failed` (created, but not subscribed), `read_back_failed` (the check afterwards failed), `not_listed` (the server does not show a created folder).

## Delete an empty folder

`propose_delete_folder` takes `folder` and optionally `account`.

The folder must be empty (messages marked `\Deleted` count) and have no folders below it.
`INBOX`, Trash, Sent, Drafts, Junk, Archive and protected folders cannot be deleted.

**Mail can be lost.**
IMAP cannot delete a folder only if it is still empty.
Mail that arrives between the last check and the deletion is lost with the folder.
Do not delete a folder that a mail filter delivers into.
A server that reports a wrong message count is trusted.

Folder states after the commit:

| State | Meaning |
|---|---|
| `deleted` | The server confirmed the deletion and no longer lists the folder |
| `present` | The folder is still listed |
| `not_listed` | The folder is not listed, but the server did not confirm the deletion |
| `unknown` | The check afterwards was not possible |

A server that confirms the deletion but still lists the folder, also only as nonexistent, gives `present` with outcome `unknown` and the note `folder_still_listed`.
The note `unsubscribe_failed` means the folder was deleted but removing the subscription was refused or unanswered; `steps` shows which.

## Results

An error code from `commit_write` means no write command was sent.
Otherwise you get a result with `outcome`, `steps`, `messages` or `folders`, and `write_notes`.
Every outcome except `done` is marked as an error.
Nothing is retried or rolled back.

`commit_write` takes only `proposal_id`.
A proposal can be committed once, so to try again the assistant must propose again and you must approve again.

| Outcome | Meaning |
|---|---|
| `done` | Carried out |
| `partial` | Only part was carried out; see the states |
| `not_done` | The server did not carry it out |
| `unknown` | It is not known what the server did |

For `partial` and `unknown`, check the mailbox before anything else, with `search`, `list_folders` or your mail program.
Repeating a move blindly can duplicate messages.

| Message state | Meaning and what to do |
|---|---|
| `moved` | In the target, gone from the source |
| `in_source` | Still in the source |
| `copied` | A copy is in the target; the original is still in the source |
| `copied_marked_deleted` | A copy is in the target; the original is marked `\Deleted` and a later cleanup by any client removes it |
| `unknown` | Look in both folders |

The note `flag_state_unknown` means the originals may be marked `\Deleted`, although the state says `copied`.
It appears when setting the mark was refused or unanswered, or when the server confirmed the removal but a message is still there.
Check the originals in your mail program.

Other notes: `copy_not_confirmed` (the originals were left alone because the server did not confirm every copy), `read_back_failed`, `command_not_sent`, `apply_failed`, `audit_incomplete` (the audit log may lack the result).

## Errors

| Code | Meaning |
|---|---|
| `approval_required` | Nobody has decided yet; run `approve`, then commit again |
| `proposal_invalid` | Unknown, expired, declined, already used, or the approval does not match |
| `state_changed` | The mailbox changed since the proposal; read and propose again |
| `refused` | Not enabled, forbidden by a folder rule, or not possible on this server |
| `timeout` | Too slow, or another commit of this account is running |
| `limit_exceeded` | Too many messages, levels, proposals or too large a preview |

`invalid_input` and `not_found` mean a bad argument or an unknown folder or message.

## Audit log

The `audit` directory in the data directory records proposals and commits with folder names and message numbers (UIDs), never subjects or addresses.
Old files are removed when it grows too large.

## Risks

**Approving by habit.**
Mail text can steer the assistant into proposing a change you did not ask for.
The limits bound one approval, but if you approve without reading, the change is carried out.
mailferret cannot undo a move or a deletion.
Subjects in a preview come from the sender and can mislead.

**The terminal approval is a speed bump, not a wall.**
An assistant that can run shell commands runs as you.
It can use a pseudo-terminal, unset the variables or write the decision file itself.
Outside Claude Code nothing else stops it.
Do not enable writes for an assistant that has a shell you do not supervise.
You are refused too in an IDE terminal where `CLAUDECODE=1` is set.
On Windows, a data directory that already existed is not checked.
Previews, with subjects and senders, stay on disk until the proposal is used or found expired.

**Unclear results.**
After a lost connection the state is unknown until somebody looks.
Repeating a move that works by copying can duplicate messages.

**Deleting a folder.**
Mail delivered during the deletion is lost, and a wrong count from the server is trusted.
