<img src="docs/brand/banner.svg" alt="mailferret by DocGerdSoft: read-only IMAP for MCP clients and Claude Code" width="100%">

[![mcp: stdio server](https://img.shields.io/badge/mcp-stdio%20server-B0457E?labelColor=3B4046)](https://modelcontextprotocol.io)
[![imap: read-only by default](https://img.shields.io/badge/imap-read--only%20by%20default-14161A?labelColor=3B4046)](docs/STATUS.md)
[![ci](https://img.shields.io/github/actions/workflow/status/DocGerd/mailferret/ci.yml?label=ci&labelColor=3B4046&color=2E7D46)](https://github.com/DocGerd/mailferret/actions/workflows/ci.yml)
[![python: 3.13+](https://img.shields.io/badge/python-3.13%2B-5E646B?labelColor=3B4046)](pyproject.toml)
[![license: MIT](https://img.shields.io/badge/license-MIT-5E646B?labelColor=3B4046)](LICENSE)

Read-only by default: folders open with `EXAMINE` and bodies are fetched with `BODY.PEEK`, so nothing is moved, flagged or marked read.

```console
$ uvx --from git+https://github.com/DocGerd/mailferret mailferret setup
```

Work in progress — see docs/STATUS.md.
