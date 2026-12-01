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
| `not_configured` | No account, no stored secret, or an invalid config. In a terminal run `mailferret setup` or `mailferret auth set <account>`; never paste a password into the chat. |
| `auth_failed` | The server rejected the login, or a pause is active. Fix the password with `mailferret auth set <account>`. No retry happens until you do. |
| `backend_unavailable` | The credential backend is not usable: for `keyring` check `DBUS_SESSION_BUS_ADDRESS` ([credentials](credentials.md)); a locked `pass` store needs one decrypt in a terminal. |
| `timeout` / `server_error` | Network, TLS or server trouble. After an indeterminate login the account pauses for a while; `mailferret accounts list` shows `login paused`. |
| `limit_exceeded` | A bound in the L-table was hit; narrow the search or lower the page size. |
| `invalid_input` | A bad argument, or `account` missing with several accounts. |
| `not_found` | Unknown account, folder or message reference. |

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

## Config file not found

- `accounts list`, `doctor` and `serve` fail when `--config` or `MAILFERRET_CONFIG` names a file that does not exist; `register` has no `--config` and checks only `MAILFERRET_CONFIG`. Fix the path, or run `mailferret setup --config <path>` to create it.
- With no `--config` and no `MAILFERRET_CONFIG`, a missing default config is not an error: no account is configured yet.

## Claude Desktop

Run `mailferret doctor --desktop-config FILE` for a config outside the default place (MSIX installs).
Restart the client after `register claude-desktop`.
