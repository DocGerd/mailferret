# Security policy

mailferret reads mail with credentials on a user's machine, so vulnerabilities matter. The threat model and guarantees are in [docs/SECURITY.md](docs/SECURITY.md).

## Reporting a vulnerability

Report privately through GitHub: **Security** tab → **Report a vulnerability** ([private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)). Do not open a public issue or pull request for a vulnerability.

Include the affected version or commit, the steps to reproduce, and the impact. Never include real credentials or real mail content; use `user@example.com` and synthetic messages.

An initial response to a report is given within 14 days through GitHub private vulnerability reporting; the fix timeline is agreed case by case. Fixes are published with an advisory that credits the reporter unless they ask otherwise.

## Scope

In scope: anything that breaks a guarantee in [docs/SECURITY.md](docs/SECURITY.md), such as a write or flag change reaching a mailbox, a credential reaching a log, tool output or config file, disabled TLS verification, or mail content being treated as instructions.

Out of scope: malware already running as the same user, and a compromised operating system or Python runtime (trust boundaries in docs/SECURITY.md §2).

## Supported versions

Only the latest release and `main` receive fixes.
