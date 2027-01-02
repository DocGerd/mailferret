# Writes

mailferret is read-only by default.
You can enable these changes per account: move messages, move messages to Trash, create a folder, delete an empty folder, rename or move a folder.
Nothing else can be changed: no flags, no drafts, no sending, no permanent deletion of messages.
Read [the risks](#risks) before you enable any of them.

Every change takes three steps:

1. The assistant proposes it. Nothing in the mailbox changes.
2. You approve it in a terminal with `mailferret approve <id>`.
3. The assistant commits it, once.

## Enable writes

Writes are enabled per account in the config, not per assistant.
Every client that reads this config gets the write tools, and so can any shell of your user, which can start `mailferret serve` itself.
A separate `--config` limits which client is offered the tools; it does not stop a shell.
Do not enable writes while any assistant with a shell you do not supervise runs as your user.

Every mailferret that reads this config (plugin, registered client, command line) must be a release that supports writes.
An older one rejects the whole config if the section holds anything but `enabled = false`, even with writes off, so its mail reading stops too.
The same holds for a release without folder renaming if `operations` lists `rename_folder` or the section sets `max_rename_folders`.

Edit the [config file](configuration.md):

```toml
[accounts.work.write]
enabled = true                  # default false
operations = ["move", "trash"]  # default none; also "create_folder", "delete_folder", "rename_folder"
trash_folder = "Trash"          # optional
protected_folders = ["Archive"] # default none
max_messages = 25               # default 25, from 1 to 100
max_rename_folders = 25         # default 25, from 1 to 100
```

- `enabled = true` needs at least one operation. `enabled = false` switches all writes off.
- `max_messages` is the most messages one move or trash may hold. A longer list is refused, not split. No tool argument can raise it.
- `max_rename_folders` is the most folders one [rename](#rename-or-move-a-folder) may affect, the folder itself included.
- `trash_folder` names the Trash folder. Without it, a trash proposal needs the server to mark exactly one folder as Trash. It cannot be `INBOX` or also protected.
- `protected_folders` are folders that no write may touch, together with everything below them.
- Write folder names as `list_folders` shows them. A name with control or format characters (such as zero-width or text-direction characters) makes the config fail to load.

Restart the client afterwards: the server reads this section only when it starts.
`mailferret doctor` shows what is enabled for each account.

### Check folder names carefully

Both keys compare names exactly.
Another letter case, another Unicode form (for example decomposed accents) or a trailing delimiter does not match.
In `protected_folders`, only a leading `INBOX` matches in any case.
Write `trash_folder` exactly as `list_folders` shows it, including the letter case of a leading `INBOX`.

- A `protected_folders` entry that matches no folder does not protect the folder you meant; it only blocks creating or renaming to that name and using folders below it. The only sign is the note `protected_folder_missing` on proposals.
- A `trash_folder` that does not match gives a note, `trash_folder_missing`, only on rename proposals. A trash proposal is then refused, and move, delete and rename may not treat your real Trash folder as Trash unless the server marks it so.
- A [rename](#rename-or-move-a-folder) is stricter in places: a name in either key that differs only in letter case can still refuse it.

## Folder rules

These apply when you propose and again when you commit.

| Folder | Allowed |
|---|---|
| `INBOX` | Everything except deleting or renaming it |
| The Trash folder itself | Only `move` out of it and `trash` into it |
| Sent, Drafts, Junk, Archive (as marked by the server) | Everything except deleting or renaming it |
| Virtual views (all, flagged, important) | Nothing |
| Protected, or below a protected folder | Nothing |
| Shared or other users' folders | Nothing |
| Folders that cannot be opened | Nothing |

A folder counts as Trash only if `trash_folder` names it or the server marks it as Trash; its name alone does not protect it.

A folder below Trash is not the Trash folder: unless another rule forbids it, `move` can put messages there.
Your server's Trash cleanup may delete mail in it too.

If the server does not say which folders are shared or special, mailferret cannot tell; list them in `protected_folders`.

## Approve a change

A proposal answers with a `proposal_id`, a preview and `expires_in_seconds`.
In your own terminal run the command below.
Type it yourself, with only the id, rather than pasting a longer line the assistant offers.

```console
$ uvx mailferret approve <id>
```

(`mailferret approve <id>` if installed as a tool.)

It shows the operation, account, folders, count and details, then asks `[y/N]`.
For a rename it shows the old and new name of every affected folder, and the method: `in_place` or `new_parent`.
The default is no.
Read the folders and the count before you answer.
Running it again before the commit replaces your answer, so you can withdraw an approval.
Then tell the assistant to commit.
A restart of the server drops all proposals.

A proposal may carry notes:

- `protected_folder_missing`: see [check folder names](#check-folder-names-carefully).
- `message_unreadable`: a message's details, such as subject and sender, could not be read. Look at it in your mail program before you approve.
- `mail_delivered_during_delete_is_lost`: a reminder on every folder deletion, see [delete an empty folder](#delete-an-empty-folder).
- `names_elsewhere_not_updated`, `trash_folder_missing`: on a rename, see [rename notes](#rename-notes).

`approve` refuses:

- where `CLAUDECODE=1` or `CLAUDE_CODE_CHILD_SESSION` is set, which includes IDE terminals opened by Claude Code;
- when its input or output is not the same terminal, for example redirected output;
- when input arrives just before the question appears. Text typed or pasted earlier is discarded. Answer only after you see the question;
- an expired proposal, or a terminal that is too narrow.

If the proposal expires while you are reading, your answer still prints `approved`, and the commit then refuses.

### Where `approve` looks

Proposals and decisions are files in the `approvals` directory inside the mailferret data directory of the machine that runs the server.
`approve` must see the same directory.
`mailferret doctor` prints the one `approve` uses in that terminal, which need not be the server's.

- Server in WSL (for example `register claude-desktop` from WSL): run `approve` inside that WSL distribution.
- Server on Windows (for example the Desktop plugin): run `approve` in a Windows terminal, not in WSL.
- A packaged (MSIX) Claude Desktop may redirect the data directory.
- A different `XDG_DATA_HOME` for the server and the terminal gives two directories.

`no such proposal in <directory>` means the server used another directory, or the proposal is gone.

## Client permissions

`commit_write` asks the client to show its own prompt on every call (`_meta["anthropic/requiresUserInteraction"]`).
For a call that Claude Code makes itself you then confirm twice, and a run with nobody to answer (`claude -p`, `dontAsk`) is meant to be denied.
Other clients may ignore the request.
The terminal approval is the control; no client setting replaces it.

Never allow or auto-approve `commit_write`, and do not use a rule that allows every mailferret tool.
In other clients, keep it set to ask every time.

The tools are `mcp__mailferret__<tool>` with a manual registration and `mcp__plugin_mailferret_mailferret__<tool>` with the plugin.
The write tools are `propose_move_messages`, `propose_trash_messages`, `propose_create_folder`, `propose_delete_folder`, `propose_rename_folder` and `commit_write`.

Optional rules for Claude Code. Put them in your user settings (`~/.claude/settings.json`); in a project file they cover that project only.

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

- The `Edit` path is the Linux default. Use the `approvals` directory the server uses; `mailferret doctor` prints the one for its own terminal, see [where approve looks](#where-approve-looks).
- Write that path as `~/...` or with two leading slashes: `Edit(//<absolute path>/**)`. A path with one leading slash is not absolute in these rules, so the rule does not cover the directory.
- On Windows the form is `Edit(//c/Users/<user>/AppData/Local/mailferret/approvals/**)`.
- Add a write tool to `deny` wherever you do not want it used at all.
- The deny rules match command text and paths only. Another spelling gets past them.

The plugin's `mail-reader` agent has no write tools.
The plugin has write tools only if the release it pins has them.
An older pinned release rejects a config whose write section holds anything but `enabled = false`, and you lose the read tools too.
So does a pinned release without folder renaming if `operations` lists `rename_folder` or the section sets `max_rename_folders`.

## Move messages

`propose_move_messages` takes `message_refs`, `target_folder` and optionally `account`.

- All refs must be from one account and folder, each named once, at most `max_messages`.
- The server needs `MOVE` or `UIDPLUS`, else the proposal is refused. Without `MOVE`, mailferret copies, marks the originals `\Deleted` and expunges only those.
- If a message, a folder or the method changed before the commit, the commit answers `state_changed`, or `refused` if a folder rule or the server now forbids it. Nothing is written.
- A server that confirms a move without saying where the copies are is reported `moved`, even if another client removed a message just before.

## Move to Trash

`propose_trash_messages` takes `message_refs` and optionally `account`.
It moves like `move`, into the Trash folder.

- The preview says whether the folder came from your config (`config`) or the server (`server`).
- A configured `trash_folder` wins over a folder the server marks as Trash. No tool then moves messages into that marked folder.
- Messages already in the chosen Trash folder answer `invalid_input`. Messages in another Trash folder are `refused`.
- A change before the commit answers `state_changed`, or `refused` if a folder rule or the server now forbids it. Nothing is written.
- Your server may delete mail in Trash on its own schedule.

## Create a folder

`propose_create_folder` takes `path`, `create_parents` (default false) and optionally `special_use` and `account`.
`path` lists the folder names level by level, for example `["Projects", "Garden"]`.

- Missing parents are created only with `create_parents`, and the preview lists every folder.
- At most 10 levels.
- A name is refused, never adjusted: empty, `.`, `..`, starting with `~`, surrounding spaces, the server's delimiter, `*`, `%`, `"`, `\`, invisible or control characters, not in composed (NFC) form, or a first name starting with `#`.
- A name or parent that looks like an existing folder (for example only another case) is refused.
- Nothing is created below any [Trash folder](#folder-rules).
- Some servers keep all personal folders inside one folder. If that folder is not `INBOX` and the server does not list it, every new folder is refused.
- A parent removed by someone else just before the commit may be recreated by the server.

Folder states after the commit: `created`, `not_created`, `unknown`.
Notes: `subscribe_failed` (created, but not subscribed: subscribe it in your mail program), `read_back_failed` (the check afterwards failed), `not_listed` (the server does not show a created folder), `special_use_not_listed` (created, but the server does not show the special use; the outcome is `unknown`).

### Special use

`special_use` marks the new folder as `archive`, `drafts` or `sent`, so mail programs treat it as that folder.
Only the last level of `path` gets it.

- The server must support it (`CREATE-SPECIAL-USE` and `SPECIAL-USE`), else the proposal is refused.
- It is refused if a folder already has that use, or if the new folder looks like your `trash_folder`.
- If the server refuses the use, the folder is not created without it. Parents created before stay (`partial`).
- The approval shows the use next to the folder name.
- mailferret cannot delete or rename the folder afterwards, because special-use folders cannot be [deleted](#delete-an-empty-folder) or renamed. Use your mail program.

## Delete an empty folder

`propose_delete_folder` takes `folder` and optionally `account`.

The folder must be empty (messages marked `\Deleted` count) and have no folders below it.
`INBOX` and protected folders cannot be deleted, nor can Trash if `trash_folder` names it or the server marks it.
Sent, Drafts, Junk and Archive cannot be deleted where the server marks them as such; otherwise list them in `protected_folders`.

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
The note `unsubscribe_failed` means the folder was deleted but removing the subscription was refused or unanswered; `steps` shows which. Remove the subscription in your mail program.

## Rename or move a folder

`propose_rename_folder` takes `folder`, optionally `new_name`, `new_parent` or `to_top_level`, and `account`.

- Rename in place: give `new_name`, one level only.
- Move: give `new_parent` (an existing folder) or `to_top_level`, not both; `new_name` is optional.
- The approval shows `new_parent` as the method for any change of parent, also to the top level; naming the present parent is `in_place`.
- All folders below go along, and the approval lists every one.
- More than `max_rename_folders` folders, the folder itself included, answer `limit_exceeded`, as does a list too large to show.
- A change before the commit answers `state_changed`, or `refused` if a folder rule or the server now forbids it. Nothing is written.
- The new last level, also a kept one, follows the name rules of [create a folder](#create-a-folder); the `#` rule applies at the top level only.
- A folder that ends up at the top level, also by a rename in place, cannot take a name that looks like the folder holding all personal folders, where your server has one. If that folder is not `INBOX` and the server does not list it, the rename is refused.

Refused, for the folder and every folder below it:

- `INBOX`, the Trash folder, Sent, Drafts, Junk, Archive (as marked by the server), virtual views;
- protected, shared or other users' folders, and folders that cannot be opened;
- a folder that a server namespace is named after, your own included;
- a name from `protected_folders` or `trash_folder` anywhere in the renamed tree, even if the server does not list it;
- folders the server does not list completely, as far as mailferret can tell.

Refused, for the new name and place:

- a parent that does not exist: an unknown `new_parent` answers `not_found`; a parent is never created;
- a parent, also the present one, that is Trash, a virtual view, protected, shared, unopenable or allows no folders below it;
- an existing folder or a look-alike, including a change of upper/lower case only;
- a protected name, the `trash_folder` name, or any place within or below Trash;
- the name of a folder that a server namespace is named after.

The same name, or a place below the folder itself, answers `invalid_input`.

A change of parent, also out of Trash, needs `trash_folder` in the config or a folder of your own that the server lists as `\Trash`.
A rename in place needs neither.
One listed only among shared or other users' folders does not count.

After a rename, old message references no longer work: search again.

### Subscriptions

Subscribed folders are subscribed under the new names and unsubscribed under the old ones, only when the rename is confirmed `done`.
A refused step does not stop the others, and the outcome stays `done`.
An unanswered step makes it `unknown` and the later ones are not sent: check your subscriptions in your mail program.

### Rename results

| Folder state | Meaning |
|---|---|
| `renamed` | Only the new name is listed, and it can be opened |
| `not_renamed` | Only the old name is listed, and it can be opened |
| `unknown` | Neither is certain |

- `partial`: some folders have the new name, others the old one. Nothing is rolled back.
- `unknown`: a state is `unknown`, the server's answer contradicts the folder list, a command was unanswered, or the list could not be read.
- For both, look with `list_folders` or your mail program, then propose again only for what is still wrong.

### Rename notes

| Note | Meaning | What to do |
|---|---|---|
| `names_elsewhere_not_updated` | On every rename: server-side filters and other mail programs may still name the old folder; mailferret cannot see or change them | Point them at the new name |
| `trash_folder_missing` | On the proposal: your `trash_folder` matches no listed folder, so your real Trash folder may not be treated as Trash | Decline, [write the name exactly](#check-folder-names-carefully), restart the client and propose again |
| `subscriptions_unchanged` | The outcome is not `done`, so no subscription was changed; it appears also when no folder was subscribed | Once the folders are as you want them, set subscriptions in your mail program |
| `unexpected_folder_listed` | A folder nobody approved appeared at or below the old or new name, for example created by another client; the outcome is `unknown` even if every state is `renamed` | Look with `list_folders` or your mail program what it is and where it belongs |
| `subscribe_failed` | The server refused to subscribe a new name | Subscribe it in your mail program |
| `unsubscribe_failed` | The server refused to unsubscribe an old name, which would show as subscribed if created again | Remove it in your mail program, if it lets you |
| `read_back_failed` | The folder list could not be read afterwards | Look with `list_folders` or your mail program |

## Results

An error code from `commit_write` means no write command was sent.
Otherwise you get a result with `outcome`, `steps`, `messages` or `folders`, and `write_notes`.
Every outcome except `done` is marked as an error.
Nothing is retried or rolled back.

`commit_write` takes only `proposal_id`.
After `approval_required`, or a `timeout` because another commit of this account is running, the proposal stays open: commit the same one again.
Once a commit has started, the proposal is used up: to try again the assistant must propose again and you must approve again.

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
| `refused` | Not enabled, forbidden by a folder rule, not possible on this server, or the `approvals` or `audit` directory cannot be used (run `mailferret doctor`) |
| `timeout` | Too slow, or another commit of this account is running |
| `limit_exceeded` | Too many messages, folders, levels or proposals, a folder name too long, or too large a preview |

`invalid_input` and `not_found` mean a bad argument or an unknown folder or message.

## Audit log

The `audit` directory in the data directory records proposals and commits with folder names and message numbers (UIDs), never subjects or addresses.
Old files are removed when it grows too large.

## Risks

**Approving by habit.**
Mail text can steer the assistant into proposing a change you did not ask for.
The limits bound one approval, but if you approve without reading, the change is carried out.
mailferret cannot undo a move, a deletion or a rename.
Subjects in a preview come from the sender and can mislead.

**The terminal approval is a speed bump, not a wall.**
An assistant that can run shell commands runs as you.
It can use a pseudo-terminal, unset the variables or write the decision file itself.
In Claude Code the extra prompt covers only its own `commit_write` call; a shell goes around that too.
The config applies to every client that reads it, so do not [enable writes](#enable-writes) while any assistant with a shell you do not supervise runs as your user.
You are refused too in an IDE terminal where `CLAUDECODE=1` is set.
On Windows, the access list of an `approvals` or `audit` directory that already existed is not checked.
Previews, with subjects and senders, stay on disk until the proposal is used or found expired.

**Unclear results.**
After a lost connection the state is unknown until somebody looks.
Repeating a move that works by copying can duplicate messages.

**Deleting a folder.**
Mail delivered during the deletion is lost, and a wrong count from the server is trusted.

**Renaming a folder** (`T-35` in [SECURITY](../SECURITY.md)).

- A folder created below it by another client just before the rename goes along; the check afterwards can report it, not prevent it.
- A folder removed and recreated just before is renamed with its new content.
- A parent removed in that moment may be created again by the server.
- A folder the server does not show you can go along unlisted.
- The new parent's access rights may apply to what moves below it and expose it to others; mailferret cannot see that.
- `done` confirms names, not that the messages are there.
- A Trash folder that neither the config nor the server names is not recognised, so it can be renamed in place, and folders within it too.
- The check afterwards does not see a folder created after it, or one put outside both the old and the new name.
- A `trash_folder` that names no folder still allows a change of parent.
- The server may apply special-use or retention rules to the new name.
- A filter that delivers to the old name may fail or create it again.
- On a server that wrongly reuses folder identifiers (UIDVALIDITY), an old reference can point to another message once a folder takes the old name.
