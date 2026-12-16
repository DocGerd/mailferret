# Changelog fragments

A PR that changes user-visible behaviour adds one fragment here and never edits `CHANGELOG.md` directly, so parallel PRs cannot conflict on it. PRs that only touch docs, CI or tooling add none.

## File name

`<number>.<category>.md`, where `<number>` is the issue or PR number and `<category>` is one of `added`, `changed`, `deprecated`, `removed`, `fixed`, `security`.

A second fragment for the same number takes a `-N` suffix: `123-2.fixed.md`.

`<number>` must be one of the `#` numbers in the closing parentheses of the line.

## Content

One line, written as the changelog bullet but without the leading `- `, ending with the reference in parentheses:

```
`mailferret doctor` reports a missing keyring backend as a warning (#123).
```

One fragment is one bullet; add more files for more entries.

## Checks and release

- `python3 -I scripts/changelog.py --check` validates the fragments and `CHANGELOG.md` (a `###` heading needs at least one bullet); CI runs it.
- `python3 -I scripts/changelog.py --release X.Y.Z` folds the fragments (and any hand-written `[Unreleased]` bullets) into a new `## [X.Y.Z]` section, updates the compare links and deletes the fragments. It refuses symlinks and is part of the release PR.
- `python3 -I scripts/changelog.py --notes X.Y.Z` prints a section's body; the release workflow uses it as the GitHub Release text.
