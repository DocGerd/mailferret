"""scripts/pypi_attestation.py against a captured PyPI integrity response (T-13)."""

from __future__ import annotations

import base64
import copy
import json
from typing import Any

import pytest

from tests.unit.plugin.support import REPO, load_script

pa = load_script("pypi_attestation")

FIXTURE = json.loads(
    (REPO / "tests/unit/plugin/fixtures/pypi_attested_release.json").read_text(encoding="utf-8")
)
REPOSITORY = "sigstore/sigstore-python"
WORKFLOW = "release.yml"
WHEEL = "sigstore-4.6.0-py3-none-any.whl"
SDIST = "sigstore-4.6.0.tar.gz"


def fixture() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return copy.deepcopy(FIXTURE["files"]), copy.deepcopy(FIXTURE["provenance"])


def verify(
    files: list[dict[str, Any]],
    provenance: dict[str, Any],
    repository: str = REPOSITORY,
    workflow: str = WORKFLOW,
    **kwargs: Any,
) -> list[str]:
    return pa.verify(files, provenance, repository, workflow, **kwargs)  # type: ignore[no-any-return]


def reencode(provenance: dict[str, Any], name: str, **changes: Any) -> None:
    attestation = provenance[name]["attestation_bundles"][0]["attestations"][0]
    statement = json.loads(base64.b64decode(attestation["envelope"]["statement"]))
    statement.update(changes)
    attestation["envelope"]["statement"] = base64.b64encode(json.dumps(statement).encode()).decode()


def test_the_attested_release_passes() -> None:
    assert verify(*fixture()) == []


def test_the_environment_is_checked_when_given() -> None:
    files, provenance = fixture()
    assert verify(files, provenance, environment=None) == []
    errors = verify(files, provenance, environment="pypi")
    assert errors
    assert all("publisher" in e for e in errors)


@pytest.mark.parametrize(
    ("repository", "workflow"),
    [
        ("attacker/sigstore-python", WORKFLOW),
        ("sigstore/sigstore-python-fork", WORKFLOW),
        (REPOSITORY, "ci.yml"),
    ],
)
def test_another_repository_or_workflow_is_refused(repository: str, workflow: str) -> None:
    errors = verify(*fixture(), repository=repository, workflow=workflow)
    assert len(errors) == 2
    assert all("publisher" in e for e in errors)


def test_repository_names_compare_case_insensitively() -> None:
    assert verify(*fixture(), repository="Sigstore/Sigstore-Python") == []
    files, provenance = fixture()
    for p in provenance.values():
        p["attestation_bundles"][0]["publisher"]["repository"] = "SigStore/Sigstore-Python"
    assert verify(files, provenance) == []
    assert verify(files, provenance, workflow="Release.yml")


def test_a_non_github_publisher_is_refused() -> None:
    files, provenance = fixture()
    provenance[WHEEL]["attestation_bundles"][0]["publisher"]["kind"] = "GitLab"
    assert any(WHEEL in e and "publisher" in e for e in verify(files, provenance))


def test_a_second_bundle_from_another_publisher_is_refused() -> None:
    files, provenance = fixture()
    bundle = copy.deepcopy(provenance[WHEEL]["attestation_bundles"][0])
    bundle["publisher"]["repository"] = "attacker/other"
    provenance[WHEEL]["attestation_bundles"].append(bundle)
    assert any("attacker/other" in e for e in verify(files, provenance))


@pytest.mark.parametrize("value", [None, {}, {"version": 1, "attestation_bundles": []}])
def test_a_file_without_provenance_is_refused(value: Any) -> None:
    files, provenance = fixture()
    provenance[WHEEL] = value
    assert any(e.startswith(f"{WHEEL}: ") for e in verify(files, provenance))
    del provenance[WHEEL]
    assert any(e == f"{WHEEL}: no provenance" for e in verify(files, provenance))


def test_a_bundle_without_attestations_is_refused() -> None:
    files, provenance = fixture()
    provenance[SDIST]["attestation_bundles"][0]["attestations"] = []
    assert any("no attestations" in e for e in verify(files, provenance))


def test_the_statement_must_name_this_file_and_digest() -> None:
    files, provenance = fixture()
    reencode(provenance, WHEEL, subject=[{"name": WHEEL, "digest": {"sha256": "0" * 64}}])
    assert any("subject is not this file" in e for e in verify(files, provenance))
    files, provenance = fixture()
    reencode(provenance, WHEEL, subject=[{"name": "other.whl", "digest": {"sha256": "0"}}])
    assert any("subject is not this file" in e for e in verify(files, provenance))


def test_the_statement_must_be_a_pypi_publish_attestation() -> None:
    files, provenance = fixture()
    reencode(provenance, WHEEL, predicateType="https://slsa.dev/provenance/v1")
    assert any("predicate type" in e for e in verify(files, provenance))
    files, provenance = fixture()
    reencode(provenance, WHEEL, _type="https://example.com/Other")
    assert any("statement type" in e for e in verify(files, provenance))


def test_an_unreadable_statement_is_refused() -> None:
    files, provenance = fixture()
    attestation = provenance[WHEEL]["attestation_bundles"][0]["attestations"][0]
    attestation["envelope"]["statement"] = "not base64 !"
    assert any("no readable statement" in e for e in verify(files, provenance))


def test_pypi_files_must_equal_the_built_files() -> None:
    files, provenance = fixture()
    local = {f["filename"]: f["hashes"]["sha256"] for f in files}
    assert verify(files, provenance, local=local) == []
    tampered = {**local, WHEEL: "0" * 64}
    assert any("!= built files" in e for e in verify(files, provenance, local=tampered))
    assert any(
        "!= built files" in e for e in verify(files, provenance, local={WHEEL: local[WHEEL]})
    )


def test_a_release_needs_its_wheel_and_its_sdist() -> None:
    files, provenance = fixture()
    only_wheel = [f for f in files if f["filename"] == WHEEL]
    assert any("lacks its wheel or its sdist" in e for e in verify(only_wheel, provenance))


def test_a_release_without_files_is_refused() -> None:
    assert verify([], {}) == ["release has no files on PyPI"]


def test_file_versions_come_from_the_filename() -> None:
    index = {"files": [*FIXTURE["files"], {"filename": "sigstore-4.5.0.tar.gz"}]}
    names = [f["filename"] for f in pa.release_files(index, "sigstore", "4.6.0")]
    assert names == [WHEEL, SDIST]
    assert pa.file_version("mailferret", "mailferret-0.1.0-py3-none-any.whl") == "0.1.0"
    assert pa.file_version("mailferret", "mailferret-0.1.0.tar.gz") == "0.1.0"
    assert pa.file_version("mailferret", "mailferret_extra-0.1.0.tar.gz") is None


@pytest.mark.parametrize(
    "url", ["http://pypi.org/simple/x/", "https://pypi.org.example.com/", "https://example.com/"]
)
def test_only_pypi_over_https_is_fetched(url: str) -> None:
    with pytest.raises(pa.CannotCheck, match="refusing"):
        pa.fetch_json(url, "application/json")


def test_workflow_comes_from_the_workflow_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    ref = "example/mailferret/.github/workflows/release.yml@refs/tags/v0.1.0"
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", ref)
    assert pa.default_workflow() == "release.yml"
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", "garbage")
    assert pa.default_workflow() is None


def test_main_needs_the_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert pa.main(["--version", "0.1.0", "--workflow", "release.yml"]) == 2


def test_main_retries_until_the_release_is_visible(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files, provenance = fixture()
    answers = iter([([], {}), (files, provenance)])
    monkeypatch.setattr(pa, "fetch_release", lambda _p, _v: next(answers))
    monkeypatch.setattr(pa.time, "sleep", lambda _s: None)
    argv = ["--project", "sigstore", "--version", "4.6.0", "--attempts", "3"]
    argv += ["--repository", REPOSITORY, "--workflow", WORKFLOW]
    assert pa.main(argv) == 0
    assert "attempt 1" in capsys.readouterr().out


def test_main_refuses_after_the_last_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    files, provenance = fixture()
    monkeypatch.setattr(pa, "fetch_release", lambda _p, _v: (files, provenance))
    monkeypatch.setattr(pa.time, "sleep", lambda _s: None)
    argv = ["--project", "sigstore", "--version", "4.6.0", "--attempts", "2"]
    argv += ["--repository", "attacker/x", "--workflow", WORKFLOW]
    assert pa.main(argv) == 1
