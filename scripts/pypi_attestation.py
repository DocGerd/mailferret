#!/usr/bin/env python3
"""Check that a PyPI release carries attestations from this repository's publish workflow (T-13).

Stdlib only. A version that merely exists on PyPI proves nothing: a name squatted between the tag
and the publish passes that. For every file of the release, PyPI's integrity API (PEP 740) must
return a provenance whose publisher is the expected GitHub repository and workflow file, and whose
statements are PyPI publish attestations for that very file digest. With `--dist`, the files and
digests must also equal the locally built distributions, and PyPI must hold no other file.

The publisher field is PyPI's own record of the identity it verified at upload; the Sigstore
bundles are not re-verified here (no vetted verifier is a dependency).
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


def file_version(project: str, filename: str) -> str | None:
    stem = re.escape(project.replace("-", "_"))
    m = re.fullmatch(rf"{stem}-([^-]+)(?:-[^-]+-[^-]+-[^-]+(?:-[^-]+)?\.whl|\.tar\.gz)", filename)
    return m[1] if m else None


def release_files(index: dict[str, object], project: str, version: str) -> list[dict[str, object]]:
    files = index.get("files")
    if not isinstance(files, list):
        raise CannotCheck("simple index: no files list")
    return [
        f
        for f in files
        if isinstance(f, dict) and file_version(project, str(f.get("filename", ""))) == version
    ]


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--project", default="mailferret")
    parser.add_argument("--version", required=True)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--workflow", default=default_workflow(), help="workflow file name")
    parser.add_argument("--environment", help="the PyPI trusted publisher's environment")
    parser.add_argument("--dist", type=Path, help="built distributions the release must equal")
    parser.add_argument("--attempts", type=int, default=1)
    parser.add_argument("--wait", type=float, default=30.0, help="seconds between attempts")
    args = parser.parse_args(argv)
    if not args.repository or not args.workflow:
        print("cannot check: set --repository and --workflow", file=sys.stderr)
        return 2
    for attempt in range(1, args.attempts + 1):
        try:
            files, provenance = fetch_release(args.project, args.version)
            if not files:
                raise CannotCheck(f"{args.project}=={args.version} is not on PyPI yet")
            local = local_digests(args.dist) if args.dist else None
            errors = verify(
                files, provenance, args.repository, args.workflow, args.environment, local
            )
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
            print(f"{args.project}=={args.version}: attested by {args.repository} {args.workflow}")
        return 1 if errors else 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
