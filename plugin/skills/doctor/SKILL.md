---
name: doctor
description: "Diagnose why the mailferret tools are missing or misbehaving in this session: checks whether the plugin server runs, finds a duplicate or suppressed registration, tests the uvx launch and runs mailferret doctor."
allowed-tools:
  - Bash(command -v uvx)
  - PowerShell(Get-Command uvx)
  - Bash(uvx --no-build --python ">=3.13,<3.16" --constraints ${CLAUDE_PLUGIN_ROOT}/constraints.txt --from mailferret==0.1.4 mailferret --version)
  - Bash(uvx --no-build --python ">=3.13,<3.16" --constraints ${CLAUDE_PLUGIN_ROOT}/constraints.txt --from mailferret==0.1.4 mailferret doctor)
---

Diagnose the mailferret plugin. Change nothing. Never ask for or accept a password in chat: credentials are stored only with `mailferret auth set` in a terminal.

## 1. Ground truth

Is the tool `mcp__plugin_mailferret_mailferret__list_accounts` in this session?

- Yes: the server runs. Call it and report the accounts and any `not_configured` error (the fix is `mailferret auth set` in a terminal). If `mcp__mailferret__list_accounts` is present too, report the duplicate: two servers run. Give the command `claude mcp remove mailferret` (add `-s user`, `-s local` or `-s project` for the scope that holds the manual entry). Stop here unless the user asks for more.
- Only `mcp__mailferret__list_accounts`: report that a manual registration suppresses the plugin server, with the same `claude mcp remove` command.
- Neither: go on to step 2.

## 2. Is `uvx` on the PATH

Use the shell tool you have. In Bash run `command -v uvx`. In PowerShell run `Get-Command uvx`. On Windows the Bash tool exists only with Git Bash.

- No result: conclusive. Install uv and put it on the PATH the client inherits, then restart the client.
- A result: inconclusive. The shell's PATH may differ from the PATH that starts MCP servers. Go on.

## 3. The plugin launch

Run this command unchanged and alone, with no `time`, pipe or chaining, which would stop the pre-approval from matching. The tool result carries no duration: ask the user how long it took (the client shows the elapsed time next to the command), and until they say, treat the duration as unknown. The `--python` range is quoted because `<` and `>` are shell metacharacters:

```
uvx --no-build --python ">=3.13,<3.16" --constraints ${CLAUDE_PLUGIN_ROOT}/constraints.txt --from mailferret==0.1.4 mailferret --version
```

- Slower than the client's MCP startup timeout (environment variable `MCP_TIMEOUT`, in milliseconds; unset means the client default, see the Claude Code documentation): the first-run download timed out the launch. The cache is warm now: tell the user to reconnect with `/mcp` or restart the client.
- Fast success: the launcher works, so suspect the PATH the client inherits (step 2).
- Failure: show the error and stop.

In PowerShell the command text is the same. Its pre-approval, and whether `${CLAUDE_PLUGIN_ROOT}` expands there, are unverified: expect a permission prompt, and if the variable stays literal, substitute the plugin's install directory.

Then run `mailferret doctor` with the same pins:

```
uvx --no-build --python ">=3.13,<3.16" --constraints ${CLAUDE_PLUGIN_ROOT}/constraints.txt --from mailferret==0.1.4 mailferret doctor
```

Explain each line of its output: config and permissions, credential backend and lookup, the TLS connection test, every registration it sees. If it reports a free-threaded Python, say so and give its advice (a GIL build of the same minor). It exits non-zero on a failure.
