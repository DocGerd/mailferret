#!/usr/bin/env python3
"""Check that a PyPI release carries attestations from this repository's publish workflow (T-13).

Stdlib only. A version that merely exists on PyPI proves nothing: a name squatted between the tag
and the publish passes that. For every file of the release, PyPI's integrity API (PEP 740) must
return a provenance whose publisher is the expected GitHub repository and workflow file, and whose
statements are PyPI publish attestations for that very file digest. With `--dist`, the files and
digests must also equal the locally built distributions, and PyPI must hold no other file.

The publisher field is PyPI's own record of the identity it verified at upload; the Sigstore
bundles are not re-verified here (no vetted verifier is a dependency).
`--print-digests` and `--expect-digests` hand the build's file digests to the publish and attest
jobs. `--marketplace` checks the version each listed plugin pins the same way as `--version`.
Exit: 0 ok, 1 refused, 2 cannot check (including a release that is not visible yet).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

INDEX = "https://pypi.org/simple/"
INTEGRITY = "https://pypi.org/integrity/"
SIMPLE_ACCEPT = "application/vnd.pypi.simple.v1+json"
INTEGRITY_ACCEPT = "application/vnd.pypi.integrity.v1+json"
PUBLISH_PREDICATE = "https://docs.pypi.org/attestations/publish/v1"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"


class CannotCheck(Exception):
    pass


class Refused(Exception):
    pass


def file_version(project: str, filename: str) -> str | None:
    stem = re.escape(project.replace("-", "_"))
    m = re.fullmatch(rf"{stem}-([^-]+)(?:-[^-]+-[^-]+-[^-]+(?:-[^-]+)?\.whl|\.tar\.gz)", filename)
    return m[1] if m else None


def release_files(index: dict[str, object], project: str, version: str) -> list[dict[str, object]]:
    files = index.get("files")
    if not isinstance(files, list):
        raise CannotCheck("simple index: no files list")
    found = []
    for f in files:
        name = str(f.get("filename", "")) if isinstance(f, dict) else repr(f)
        file_ver = file_version(project, name) if isinstance(f, dict) else None
        if file_ver is None:
            raise Refused(f"{project}: file {name!r} has a name this check cannot parse")
        if file_ver == version:
            found.append(f)
    return found


def statement_errors(name: str, attestation: object, sha256: str) -> list[str]:
    try:
        envelope = attestation["envelope"]  # type: ignore[index]
        statement = json.loads(base64.b64decode(envelope["statement"], validate=True))
    except (KeyError, TypeError, ValueError, binascii.Error):
        return [f"{name}: an attestation has no readable statement"]
    errors = []
    if statement.get("_type") != STATEMENT_TYPE:
        errors.append(f"{name}: statement type {statement.get('_type')!r}")
    if statement.get("predicateType") != PUBLISH_PREDICATE:
        errors.append(f"{name}: predicate type {statement.get('predicateType')!r}")
    subjects = statement.get("subject")
    if not (
        isinstance(subjects, list)
        and len(subjects) == 1
        and isinstance(subjects[0], dict)
        and subjects[0].get("name") == name
        and subjects[0].get("digest", {}).get("sha256") == sha256
    ):
        errors.append(f"{name}: attestation subject is not this file and digest")
    return errors


def provenance_errors(
    name: str,
    sha256: str,
    provenance: object,
    repository: str,
    workflow: str,
    environment: str | None,
) -> list[str]:
    if not isinstance(provenance, dict) or provenance.get("version") != 1:
        return [f"{name}: no provenance"]
    bundles = provenance.get("attestation_bundles")
    if not isinstance(bundles, list) or not bundles:
        return [f"{name}: provenance has no attestation bundle"]
    # GitHub owner and repository names are case-insensitive; the workflow file and environment are not.
    expected = {"kind": "GitHub", "repository": repository.casefold(), "workflow": workflow}
    if environment is not None:
        expected["environment"] = environment
    errors = []
    for bundle in bundles:
        publisher = bundle.get("publisher") if isinstance(bundle, dict) else None
        seen = (
            {**publisher, "repository": str(publisher.get("repository")).casefold()}
            if isinstance(publisher, dict)
            else None
        )
        if seen is None or any(seen.get(k) != v for k, v in expected.items()):
            errors.append(f"{name}: publisher {json.dumps(publisher)} != {json.dumps(expected)}")
            continue
        attestations = bundle.get("attestations")
        if not isinstance(attestations, list) or not attestations:
            errors.append(f"{name}: a bundle has no attestations")
            continue
        for attestation in attestations:
            errors += statement_errors(name, attestation, sha256)
    return errors


def verify(
    files: list[dict[str, object]],
    provenance: dict[str, object],
    repository: str,
    workflow: str,
    environment: str | None = None,
    local: dict[str, str] | None = None,
) -> list[str]:
    """Findings for one release; empty means every file is attested by the expected workflow."""
    errors = []
    if not files:
        return ["release has no files on PyPI"]
    seen = {}
    for f in files:
        name = str(f["filename"])
        hashes = f.get("hashes")
        sha256 = hashes.get("sha256") if isinstance(hashes, dict) else None
        if not isinstance(sha256, str):
            errors.append(f"{name}: PyPI lists no sha256")
            continue
        seen[name] = sha256
        errors += provenance_errors(
            name, sha256, provenance.get(name), repository, workflow, environment
        )
    if not any(n.endswith(".whl") for n in seen) or not any(n.endswith(".tar.gz") for n in seen):
        errors.append("release lacks its wheel or its sdist")
    if local is not None and seen != local:
        errors.append(f"PyPI files {sorted(seen.items())} != built files {sorted(local.items())}")
    return errors


def fetch_json(url: str, accept: str) -> object:
    if not url.startswith("https://pypi.org/"):
        raise CannotCheck(f"refusing to fetch {url}")
    request = urllib.request.Request(url, headers={"Accept": accept})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise CannotCheck(f"{url}: HTTP {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise CannotCheck(f"{url}: {exc}") from exc


def local_digests(dist: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(dist.iterdir())
        if p.is_file() and p.name != ".gitignore"
    }


def fetch_release(project: str, version: str) -> tuple[list[dict[str, object]], dict[str, object]]:
    index = fetch_json(f"{INDEX}{project}/", SIMPLE_ACCEPT)
    if not isinstance(index, dict):
        raise CannotCheck(f"{project} is not on the PyPI simple index yet")
    files = release_files(index, project, version)
    provenance: dict[str, object] = {}
    for f in files:
        url = f.get("provenance")
        if isinstance(url, str):
            if not url.startswith(INTEGRITY):
                raise CannotCheck(f"unexpected provenance URL {url}")
            provenance[str(f["filename"])] = fetch_json(url, INTEGRITY_ACCEPT)
    return files, provenance


def default_workflow() -> str | None:
    ref = os.environ.get("GITHUB_WORKFLOW_REF", "")
    m = re.fullmatch(r"[^/]+/[^/]+/\.github/workflows/([^/@]+)@.+", ref)
    return m[1] if m else None


def digests_from(text: str) -> dict[str, str]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CannotCheck(f"digests are not JSON: {exc}") from exc
    if (
        not isinstance(data, dict)
        or not data
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items())
    ):
        raise CannotCheck("digests are not a non-empty JSON object of file name to sha256")
    return data


def dist_digests(dist: Path) -> dict[str, str]:
    try:
        found = local_digests(dist)
    except OSError as exc:
        raise CannotCheck(f"{dist}: {exc}") from exc
    if not found:
        raise CannotCheck(f"{dist} holds no files")
    return found


def digest_differences(expected: dict[str, str], actual: dict[str, str]) -> list[str]:
    errors = [f"{n}: not in the built files" for n in sorted(actual.keys() - expected.keys())]
    errors += [f"{n}: built file is missing" for n in sorted(expected.keys() - actual.keys())]
    errors += [
        f"{n}: sha256 {actual[n]} != built {expected[n]}"
        for n in sorted(expected.keys() & actual.keys())
        if expected[n] != actual[n]
    ]
    return errors


def read_marketplace(path: Path) -> list[str]:
    """The pinned version of every plugin the marketplace lists; empty when it lists none."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CannotCheck(f"{path}: {exc}") from exc
    listed = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(listed, list):
        raise CannotCheck(f"{path}: no `plugins` list")
    root = path.resolve().parent.parent
    versions = []
    for entry in listed:
        if not isinstance(entry, dict):
            raise CannotCheck(f"{path}: a plugin entry is not an object")
        pinned = entry.get("version")
        source = entry.get("source", "./plugin")
        if isinstance(source, str):
            manifest = manifest_version(root, source)
            if pinned is not None and pinned != manifest:
                raise Refused(f"{path}: entry version {pinned!r} != plugin.json {manifest!r}")
            pinned = manifest
        if not isinstance(pinned, str) or not pinned:
            raise CannotCheck(f"{path}: a plugin entry has no string version")
        versions.append(pinned)
    return sorted(set(versions))


def manifest_version(root: Path, source: str) -> object:
    manifest = (root / source / ".claude-plugin" / "plugin.json").resolve()
    if not manifest.is_relative_to(root.resolve()):
        raise CannotCheck(f"plugin source {source!r} leaves the repository")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CannotCheck(f"{source}: plugin.json: {exc}") from exc
    return data.get("version") if isinstance(data, dict) else None


def check_release(args: argparse.Namespace, version: str, dist: Path | None) -> int:
    for attempt in range(1, args.attempts + 1):
        try:
            files, provenance = fetch_release(args.project, version)
            if not files:
                raise CannotCheck(f"{args.project}=={version} is not on PyPI yet")
            local = local_digests(dist) if dist else None
            errors = verify(
                files, provenance, args.repository, args.workflow, args.environment, local
            )
        except Refused as exc:
            print(exc, file=sys.stderr)
            return 1
        except (CannotCheck, OSError) as exc:
            if attempt == args.attempts:
                print(f"cannot check: {exc}", file=sys.stderr)
                return 2
            print(f"attempt {attempt}: {exc}; retrying", flush=True)
            time.sleep(args.wait)
            continue
        if errors and attempt < args.attempts:
            print(
                f"attempt {attempt}: {len(errors)} findings; retrying (index may lag)", flush=True
            )
            time.sleep(args.wait)
            continue
        for err in errors:
            print(err, file=sys.stderr)
        if not errors:
            print(f"{args.project}=={version}: attested by {args.repository} {args.workflow}")
        return 1 if errors else 0
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--project", default="mailferret")
    parser.add_argument("--version")
    parser.add_argument("--marketplace", type=Path, help="check the versions its plugins pin")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--workflow", default=default_workflow(), help="workflow file name")
    parser.add_argument("--environment", help="the PyPI trusted publisher's environment")
    parser.add_argument("--dist", type=Path, help="built distributions the release must equal")
    parser.add_argument("--print-digests", action="store_true", help="print the --dist digests")
    parser.add_argument("--expect-digests", help="JSON from --print-digests; --dist must equal it")
    parser.add_argument("--attempts", type=int, default=1)
    parser.add_argument("--wait", type=float, default=30.0, help="seconds between attempts")
    args = parser.parse_args(argv)
    local_mode = args.print_digests or args.expect_digests is not None
    if local_mode:
        if args.print_digests == (args.expect_digests is not None) or not args.dist:
            parser.error("give --dist with exactly one of --print-digests and --expect-digests")
        if args.version or args.marketplace:
            parser.error("--print-digests and --expect-digests take no --version or --marketplace")
        try:
            actual = dist_digests(args.dist)
            if args.print_digests:
                print(json.dumps(actual, sort_keys=True, separators=(",", ":")))
                return 0
            errors = digest_differences(digests_from(args.expect_digests), actual)
        except CannotCheck as exc:
            print(f"cannot check: {exc}", file=sys.stderr)
            return 2
        for err in errors:
            print(err, file=sys.stderr)
        if not errors:
            print(f"{args.dist}: equals the built files")
        return 1 if errors else 0
    if (args.version is None) == (args.marketplace is None):
        parser.error("give exactly one of --version and --marketplace")
    if args.marketplace and args.dist:
        parser.error("--marketplace takes no --dist")
    if not args.repository or not args.workflow:
        print("cannot check: set --repository and --workflow", file=sys.stderr)
        return 2
    if args.version:
        return check_release(args, args.version, args.dist)
    try:
        versions = read_marketplace(args.marketplace)
    except Refused as exc:
        print(exc, file=sys.stderr)
        return 1
    except CannotCheck as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    if not versions:
        print("marketplace lists no plugin; nothing to check")
        return 0
    return max(check_release(args, version, None) for version in versions)


if __name__ == "__main__":
    sys.exit(main())
