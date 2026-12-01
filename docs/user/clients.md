# Clients

mailferret is a stdio MCP server: `mailferret serve`.
Add an account first ([getting started](getting-started.md)).

## Claude Code, manual registration

```console
$ mailferret register claude-code
```

- `--scope user|project|local` (default `user`) is passed to `claude mcp add-json`, which owns its own file format.
- `--scope project` prints a warning on stderr: the entry holds machine-specific absolute paths and `.mcp.json` is usually committed. Prefer `user` or `local`.
- `--print` shows the entry and the launch command and changes nothing.
- It needs the `claude` CLI and a launcher: `uvx`, or a persistent install (pipx, `uv tool install`, venv).
- With neither it fails with `no usable launcher`, writes nothing and prints no command; use `--print` for the snippet.
- It backs up the file it changes before the change.
- It refuses when the mailferret plugin is installed, because two servers would start. `--force` registers anyway.
- The entry launches `mailferret serve` with no `--config` and no environment, so the server reads the default config location. For another location put `"env": {"MAILFERRET_CONFIG": "<path>"}` in the entry's JSON (`claude mcp add-json` accepts it; `claude mcp add` takes `-e MAILFERRET_CONFIG=<path>`), or add `--config <path>` to its args.
- If an entry already exists, `claude mcp remove mailferret --scope <scope>` and register again.

The tools then appear as `mcp__mailferret__<tool>`.

## Claude Code plugin

The plugin lives in `plugin/` and the repository is its own marketplace (`.claude-plugin/marketplace.json`).
It adds the `mail-reader` agent and the `doctor` and `setup` skills.
The plugin pins a PyPI release; the pin follows the mailferret releases.

In Claude Code:

```console
/plugin marketplace add DocGerd/mailferret
/plugin install mailferret@mailferret
```

The CLI equivalents are `claude plugin marketplace add DocGerd/mailferret` and `claude plugin install mailferret@mailferret`.

`mail-reader` is allowed only the mailferret read tools, so mail text is read in a context without shell or web tools.
Use it for any task that reads mail.

The plugin's tools appear as `mcp__plugin_mailferret_mailferret__<tool>`.
If tools are missing or doubled, run the `doctor` skill.

## Claude Desktop

Plugin route: Customize, Plugins, Add, Add marketplace, `DocGerd/mailferret`, then install mailferret.
The plugin's MCP server runs on your own computer, so it works in Desktop sessions that run locally and in Claude Code, not in sessions that run in the cloud.
It needs `uv` and a one-time `mailferret setup` on that same machine. When Desktop runs on Windows, that means the Windows side, not WSL; if mailferret is set up in WSL, use `mailferret register claude-desktop` from WSL instead.

### Plugin on Windows

Run steps 1 to 3 in a Windows terminal (PowerShell), not WSL.

1. Install uv, then open a new terminal:

   ```console
   > powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

2. Add the account. It asks for account id, preset, host, login, backend and the password at a hidden prompt. Choose `keyring` (Windows Credential Locker). Providers with 2FA need an app password.

   ```console
   > uvx mailferret setup
   ```

3. Check:

   ```console
   > uvx mailferret doctor
   ```

<<<<<<< HEAD
   For a plugin install the `MSIX ... pass --desktop-config` WARN and `no mailferret registration was found` are expected and harmless (issue #204).
4. Ask Claude to list the mail folders. If Desktop was already running before uv was installed, no server was running to reload: fully quit it from the tray icon (closing the window is not enough) and start it once. Otherwise the running server picks up the first account on the next call.
=======
   For a plugin install the MSIX WARN (`not needed if you installed the plugin`) and `no mailferret registration was found in any client config; a plugin install is not visible to doctor, and that is fine` are expected and harmless (issue #204).
4. Fully quit Desktop (tray icon, Quit; closing the window is not enough), start it again, and in a new conversation ask Claude to list the mail folders.
>>>>>>> 42d079a (fix(cli): doctor wording and echo limits, backend selection errors, auth set marker message)

If Claude reports no account, see [troubleshooting](troubleshooting.md#claude-desktop).
The plugin's `setup` skill walks through the same steps.

### Register fallback

For any Desktop setup:

```console
$ mailferret register claude-desktop
```

- It edits `claude_desktop_config.json`, with a backup first and an atomic write.
- `--desktop-config FILE` is required for a Windows MSIX install or when no config is found.
- From WSL it edits the Windows-side config and writes a launcher script into the mailferret data directory.
- `--print` shows the entry; `--force` replaces a different existing entry.
- The entry has no `--config` and no `env`, so the server reads the default config location.
- Native (non-WSL) install: for another location add `"env": {"MAILFERRET_CONFIG": "<path>"}` to the entry in `claude_desktop_config.json`, or `--config <path>` to its args. A later `register claude-desktop` then sees a different entry and needs `--force`.
- From WSL a custom location is not supported: the launcher script is one `exec` line that forwards no extra arguments, `wsl.exe --exec` starts no shell so profile files are not read, and a Windows-side `env` does not reach the WSL process. The default location is used.

Restart Claude Desktop afterwards.

## Any other MCP client

Add a stdio server whose command is `mailferret` with the argument `serve`:

```json
{
  "mcpServers": {
    "mailferret": {
      "command": "mailferret",
      "args": ["serve"]
    }
  }
}
```

- Use an absolute path for `command` if the client's PATH lacks it.
- `serve` takes `--config FILE`; `MAILFERRET_CONFIG` also works.
- Give the entry no secrets: the server reads its own config and credential store.

## claude.ai (zip upload)

Unverified: [ARCHITECTURE](../ARCHITECTURE.md#10-phase-2-verification-items) item 9 lists it as open.
The documented rule is that a zip upload accepts the plugin manifest in one top-level directory and refuses a top-level `bin/`; the plugin layout has no `bin/`.
So: zip the `plugin/` directory so that `.claude-plugin/plugin.json` sits in one top-level directory of the archive, and upload that zip where your claude.ai plan accepts plugins.

## Check registrations

```console
$ mailferret doctor
```

It lists every registration it can see.
For a Claude Desktop config in a non-default place add `--desktop-config FILE` (repeatable).
