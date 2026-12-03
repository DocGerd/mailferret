# Credentials

Secrets never go in the config, the repo, logs or chat.
Store a password in a terminal:

```console
$ mailferret auth set <account>
```

- It prompts twice without echo.
- `--stdin` reads the password from stdin instead (for scripts); it is refused in agent sessions (Claude Code or other agents), detected by `CLAUDECODE=1` or `CLAUDE_CODE_CHILD_SESSION`.
- Without a TTY and without `--stdin` it refuses.
- Never paste a password into a chat with an assistant. If a tool reports `not_configured`, run the named command in a terminal.

Other commands:

- `mailferret auth retry <account>`: allow one more login after you changed the secret outside mailferret. Needs a TTY and refuses under Claude Code.
- `mailferret accounts list`: login state per account.

After a server rejects a login, mailferret makes no further attempt until you run `auth set` (or `auth retry`). This prevents account lockouts. See `T-16` in [SECURITY](../SECURITY.md).

## Backends

Set per account with `credential_backend` (see [configuration](configuration.md)).

### `keyring` (default)

The operating system store, through the `keyring` library:

- macOS: Keychain
- Windows: Credential Locker
- Linux: a Secret Service provider (for example GNOME Keyring or KeePassXC)

On Linux the session bus must be reachable.
mailferret never discovers it: export `DBUS_SESSION_BUS_ADDRESS` in the environment that starts `mailferret`, for example `unix:path=/run/user/<uid>/bus`.
Only `unix:` entries with exactly one of `path` or `abstract` are accepted, and a `path` must be absolute.
Clients launched from a desktop session normally inherit it; a bare SSH session or a service does not.
`mailferret doctor` prints one line naming the problem and a fix when it is unset, malformed or points nowhere, for example:

```console
[FAIL] account work: the system keyring is not usable: DBUS_SESSION_BUS_ADDRESS is unset; export it, for example `export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus` (needs a running session bus and a Secret Service provider)
```

If no Secret Service provider runs, it says that no usable keyring backend is available.
Error messages from `setup`, `auth set` and the tools name a short cause; see [credential backend causes](troubleshooting.md#credential-backend-causes).

### `command`

mailferret runs your command; no shell is involved.
The first word must resolve to an absolute path (`setup` resolves it for you).

```toml
[accounts.work.credential_command]
get = ["/usr/bin/pass", "show", "mailferret/work"]
set = ["/usr/bin/pass", "insert", "--multiline", "--force", "mailferret/work"]
```

- `get` prints the secret on stdout.
- `set` (optional) reads the secret from stdin. Without it, store the secret with your own tool; `setup` then asks you to confirm and binds the account to what `get` returns. At the `setup` prompt for the set command, answer `-` for none.
- `env` may hold only `PASSWORD_STORE_GPG_OPTS`, `PASSWORD_STORE_DIR`, `GNUPGHOME` and `PASSWORD_STORE_SIGNING_KEY`.

### WSL

A desktop keyring is rarely available on WSL.
On WSL, `mailferret doctor` adds the `pass` pointer to the failing keyring line.
`mailferret setup` detects WSL and defaults to the `command` backend with `pass` commands.

1. Install `pass` and `gnupg` in the distribution.
2. Create a key (`gpg --quick-generate-key user@example.com`) and initialise the store (`pass init user@example.com`).
3. Run `mailferret setup` and accept the suggested get and set commands for `mailferret/<account>` (answer `-` to the set prompt to store the secret yourself).
4. If `get` is a `pass` command, `setup` adds `PASSWORD_STORE_GPG_OPTS = "--pinentry-mode=error"` itself.

Why `--pinentry-mode=error`: a server has no terminal, so a passphrase prompt must fail at once instead of hanging.
When the store is locked, `mailferret doctor` reports `locked`: decrypt any entry once (`pass show mailferret/<account>`) in a terminal to warm the gpg-agent, then retry.

mailferret never overrides git or `pass` signing: `pass insert` follows your own configuration, and `PASSWORD_STORE_SIGNING_KEY` is forwarded from the launching environment or `env`.
Git reads its config from `HOME` and `XDG_CONFIG_HOME`; a config redirected with `GIT_CONFIG_GLOBAL` or similar is not seen, so put signing in the store repository's own config or in `~/.gitconfig`.
If your store signs commits, the gpg-agent must be unlocked; a non-interactive run cannot prompt and fails with "pass could not commit to the store (for example signing failed); unlock your GPG agent (decrypt an entry once in a terminal) or fix your git signing setup".
`pass` itself exits 0 when the commit fails; mailferret detects a signing failure (GPG, X.509 or SSH) from the commit-failure marker on stderr (`failed to sign` or `failed to write commit object`) and reports the same error. Other failed commits, such as a store hook rejection or a missing git identity, print no marker: `pass` exits 0 and `set` can report success although the entry is written but not committed.
A `set` that times out with a `pass` command gets a similar hint: unlock the agent and retry.

If you prefer `keyring` on WSL, you need a running Secret Service provider and an exported `DBUS_SESSION_BUS_ADDRESS` as above.

## Custom CA

Certificate verification is always on.
For a private CA set `ca_file` on the account to a PEM file.
