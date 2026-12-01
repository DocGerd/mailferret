# Getting started

## Install

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13 or newer.

```console
$ uvx --from git+https://github.com/DocGerd/mailferret mailferret setup
```

`uvx mailferret setup` applies after the first PyPI release.

For a persistent command, install it as a tool (`uv tool install git+https://github.com/DocGerd/mailferret`) and run `mailferret ...` directly.

## Add an account

```console
$ mailferret setup
```

`setup` asks for:

- an account id (starts with a lowercase letter or digit, then lowercase letters, digits, `_`, `-`; at most 32 characters)
- a provider preset (default `generic`), or `none` for a manual entry (see [configuration](configuration.md#presets))
- host and TLS mode, unless the preset supplies them; with `none` also the port
- the login
- the credential backend: `keyring` or `command` (default on WSL)
- the password, at a hidden prompt

A preset fixes the TLS mode and port (`generic`: implicit TLS on the default port).
For STARTTLS or another port, choose `none` or pass `--tls` / `--port`.
A wrong answer to the account id or login (for a preset that needs the full address) is asked again; the same mistake in a flag fails at once.

It then writes the config, stores the password and tests the connection read-only: one login and `EXAMINE INBOX`.
A failed login is never retried.

Non-interactive form (the password comes from stdin; refused under Claude Code; `--preset` defaults to `generic`):

```console
$ mailferret setup --stdin --account work --preset generic --host imap.example.com \
    --login user@example.com --backend keyring
```

See [credentials](credentials.md) for where the password goes.

## Check

```console
$ mailferret accounts list
$ mailferret doctor
```

`accounts list` shows each account, its login and host, its backend and its login state; it reads no secret.
`doctor` checks config, credentials, the TLS connection and client registrations, and changes nothing.

## Connect a client

See [clients](clients.md).
