# Troubleshooting

Start with:

```console
$ mailferret doctor
```

It changes nothing and checks the config, credential backend and lookup, the TLS connection (no login is sent) and every client registration it can see.
It exits non-zero on a failure.
Inside Claude Code, the plugin's `doctor` skill does the same from the session.

## Tool errors

| Code | Meaning and fix |
|---|---|
| `not_configured` | No account, no stored secret, or an invalid config. In a terminal run `uvx mailferret setup` (`mailferret setup` if installed as a tool) or `mailferret auth set <account>`; never paste a password into the chat. |
| `auth_failed` | The server rejected the login, or a pause is active. Fix the password with `mailferret auth set <account>`. No retry happens until you do. |
| `backend_unavailable` | The credential backend is not usable; the message names the cause, see [credential backend causes](#credential-backend-causes). A locked `pass` store needs one decrypt in a terminal. |
| `timeout` / `server_error` | Network, TLS or server trouble. `the server certificate was not accepted`: if the server uses a private CA, set `ca_file` on the account; otherwise check the host name (a mismatch, an expired certificate or an intercepted connection fail the same way). Never trust a certificate you did not expect. `server_error: credential backend failed: ...` is a backend cause: see [credential backend causes](#credential-backend-causes). After an indeterminate login the account pauses for a while; `mailferret accounts list` shows `login paused`. |
| `limit_exceeded` | A bound in the L-table was hit; narrow the search or lower the page size. |
| `invalid_input` | A bad argument, or `account` missing with several accounts. |
| `not_found` | Unknown account, folder or message reference. |
| `approval_required`, `proposal_invalid`, `state_changed`, `refused` | Write tools only; see [writes](writes.md#errors). |

## Writes

- No write tools: check `enabled` and `operations` with `mailferret doctor`, then restart the client.
- All mail tools are gone after you edited `[accounts.<id>.write]`: a mailferret that reads this config is older than writes and rejects it. Update it, or remove the section; see [enable writes](writes.md#enable-writes). The same happens with a release older than folder renaming if `operations` lists `rename_folder` or the section sets `max_rename_folders`: remove those two, or use a newer release. `doctor` from a newer install does not show this.
- `no such proposal in <directory>`: run `approve` where the server runs, see [where approve looks](writes.md#where-approve-looks).
- `refused inside Claude Code` or `stdin is not a terminal`: run `approve` in your own terminal.

## Credential backend causes

Credential errors name a short, fixed cause, for example `credential backend failed: the command exited with status 3`.
The command's own output, arguments and environment are never shown.
`mailferret doctor` prints the same causes and, for an unusable `keyring`, one line with the fix.

| Cause | Fix |
|---|---|
| `DBUS_SESSION_BUS_ADDRESS is unset` | Export it in the environment that starts `mailferret`, for example `export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus`; it needs a running session bus and a Secret Service provider. |
| ``DBUS_SESSION_BUS_ADDRESS has no usable `unix:` entry`` | Use a `unix:path=...` or `unix:abstract=...` address, as in the example above; a `path` must be absolute. |
| `the socket named in DBUS_SESSION_BUS_ADDRESS does not exist` | Start the session bus or correct the address. |
| `no usable keyring backend is available` | Install and start a Secret Service provider (GNOME Keyring, KeePassXC). On WSL prefer a `pass` command backend ([credentials](credentials.md#wsl)). |
| ``the active keyring backend is not on the supported list; use the `command` credential source (`credential_backend = "command"`)`` | Set `credential_backend = "command"` and use a `command` credential source ([credentials](credentials.md)). |
| `the keyring is locked; unlock it` | Unlock the keyring (log in to the desktop keyring or unlock it in its own tool), then retry. |
| `the keyring probe timed out` | The Secret Service provider did not answer in time; check that it runs and is not waiting on a prompt. |
| `the keyring probe failed` | Run `mailferret doctor`; the keyring raised an error it could not classify. |
| `the command was not found` / `is not executable` / `could not be started` | Check the first word of the `get` or `set` command: an existing, executable file. |
| `the command could not be started` on Windows, with no `SYSTEMROOT` or one that is not an existing absolute directory | Define `SYSTEMROOT` (normally `C:\Windows`) in the environment that starts `mailferret`. |
| `the command is not an absolute path` | Give the full path (`mailferret setup` resolves it). |
| `the configured command environment is not allowed` | `env` may hold only the allowed `PASSWORD_STORE_*` and `GNUPGHOME` names, without line breaks, and only the allowed `PASSWORD_STORE_GPG_OPTS` tokens ([credentials](credentials.md#command)). |
| `the data directory cannot be created` | Check that the data directory's parent exists and is writable. |
| `the command exited with status N` / `was killed by signal N` | Run the command yourself in a terminal to see why it fails. |

## Connection

- `tls_verify_failed`: for a private CA set `ca_file` on the account. Verification cannot be turned off.
- Wrong port or TLS mode: `implicit` is usually 993, `starttls` 143.
- `starttls_unavailable`: the server lacks STARTTLS; try `tls = "implicit"`.

## Tools missing in Claude Code

- Run the `doctor` skill, or `mailferret doctor`.
- Two tool sets (`mcp__mailferret__*` beside `mcp__plugin_mailferret_mailferret__*`) mean a manual registration duplicates the plugin: `claude mcp remove mailferret` (add `-s user`, `-s local` or `-s project` for its scope).
- `register claude-code` fails with `already exists`: an entry from an earlier registration is in that scope. Run `claude mcp remove mailferret --scope <scope>`, then register again (`--force` only bypasses the plugin check).
- A launcher (`uvx`) missing from the PATH the client inherits is a silent start failure. Install uv, put it on that PATH and restart the client.
- A slow first launch can exceed the client's MCP startup timeout; reconnect with `/mcp` once the download is cached.
- On a free-threaded Python, `doctor` advises installing the GIL build of the same minor.

## A PDF attachment has no text

- Notes `unsupported` and `memory_cap_unavailable` together: the PDF worker's memory cap leaves no room to load the PDF reader. On a free-threaded Python, install the GIL build of the same minor; if you lowered `pdf_worker_memory_bytes` under `[limits]`, raise it again.

## Config file not found

- `accounts list`, `doctor` and `serve` fail when `--config` or `MAILFERRET_CONFIG` names a file that does not exist; `register` has no `--config` and checks only `MAILFERRET_CONFIG`. Fix the path, or run `mailferret setup --config <path>` to create it.
- With no `--config` and no `MAILFERRET_CONFIG`, a missing default config is not an error: no account is configured yet.

## Claude Desktop

Run `mailferret doctor --desktop-config FILE` for a config outside the default place (MSIX installs).
Restart the client after `register claude-desktop`.

- Claude says no account is configured after setup: ask again, a running server picks up its first account on the next tool call. If it still does, run `uvx mailferret doctor`; if the server never started, fully quit Desktop from the tray icon (closing the window is not enough) and start it again. A server that already has an account does not reload: restart the client after adding another.
- With the plugin, `doctor` reports (as `info`) an MSIX install whose config it did not check (`--desktop-config`) and reports `no mailferret registration was found in any client config; a plugin install is not visible to doctor, and that is fine`. Both are expected and harmless (issue #204).
- Walkthrough: [clients](clients.md#plugin-on-windows).
