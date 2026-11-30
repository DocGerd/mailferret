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

- an account id (lowercase letters, digits, `_`, `-`)
- a provider preset, or `none` for a manual entry (see [configuration](configuration.md#presets))
- host and TLS mode, unless the preset supplies them
- the login
- the credential backend: `keyring` or `command` (default on WSL)
- the password, at a hidden prompt

It then writes the config, stores the password and tests the connection read-only: one login and `EXAMINE INBOX`.
A failed login is never retried.

Non-interactive form (the password comes from stdin; refused under Claude Code):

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

`accounts list` shows each account, its login state and its backend; it reads no secret.
`doctor` checks config, credentials, the TLS connection and client registrations, and changes nothing.

## Connect a client

See [clients](clients.md).
