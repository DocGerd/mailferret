"""scripts/pypi_attestation.py against a captured PyPI integrity response (T-13)."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path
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


# --- the build's digests ---------------------------------------------------------------------


def make_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / WHEEL).write_bytes(b"wheel")
    (dist / SDIST).write_bytes(b"sdist")
    (dist / ".gitignore").write_text("*\n", encoding="utf-8")
    return dist


def printed_digests(dist: Path, capsys: pytest.CaptureFixture[str]) -> str:
    assert pa.main(["--dist", str(dist), "--print-digests"]) == 0
    return capsys.readouterr().out.strip()


def expect(dist: Path, digests: str) -> int:
    return int(pa.main(["--dist", str(dist), "--expect-digests", digests]))


def test_the_digests_print_as_one_json_line_of_every_dist_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = printed_digests(make_dist(tmp_path), capsys)
    assert "\n" not in out
    assert json.loads(out) == {
        WHEEL: hashlib.sha256(b"wheel").hexdigest(),
        SDIST: hashlib.sha256(b"sdist").hexdigest(),
    }


def test_the_printed_digests_are_accepted_for_the_same_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = make_dist(tmp_path)
    assert expect(dist, printed_digests(dist, capsys)) == 0


def test_a_swapped_added_or_removed_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = make_dist(tmp_path)
    digests = printed_digests(dist, capsys)
    (dist / WHEEL).write_bytes(b"swapped")
    assert expect(dist, digests) == 1
    assert WHEEL in capsys.readouterr().err
    (dist / WHEEL).write_bytes(b"wheel")
    (dist / "extra-4.6.0.tar.gz").write_bytes(b"x")
    assert expect(dist, digests) == 1
    assert "extra-4.6.0.tar.gz" in capsys.readouterr().err
    (dist / "extra-4.6.0.tar.gz").unlink()
    (dist / SDIST).unlink()
    assert expect(dist, digests) == 1
    assert SDIST in capsys.readouterr().err


@pytest.mark.parametrize("digests", ["", "not json", "[]", "{}", '{"a": 1}', "null"])
def test_unusable_expected_digests_cannot_be_checked(tmp_path: Path, digests: str) -> None:
    assert expect(make_dist(tmp_path), digests) == 2


def test_an_empty_or_missing_dist_cannot_be_checked(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert pa.main(["--dist", str(empty), "--print-digests"]) == 2
    assert pa.main(["--dist", str(tmp_path / "missing"), "--print-digests"]) == 2
    assert expect(empty, '{"a": "b"}') == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["--print-digests"],
        ["--dist", "d", "--print-digests", "--expect-digests", "{}"],
        ["--dist", "d", "--print-digests", "--version", "1.0.0"],
        [],
        ["--version", "1.0.0", "--marketplace", "m.json"],
        ["--marketplace", "m.json", "--dist", "d"],
    ],
)
def test_contradictory_arguments_are_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        pa.main(argv)
    assert exc.value.code == 2


# --- unparseable file names ------------------------------------------------------------------


def test_a_file_name_that_cannot_be_parsed_is_refused() -> None:
    index = {"files": [*FIXTURE["files"], {"filename": "sigstore-4.6.0.zip"}]}
    with pytest.raises(pa.Refused, match=r"sigstore-4\.6\.0\.zip"):
        pa.release_files(index, "sigstore", "4.6.0")
    for odd in ({}, {"filename": 3}, "sigstore-4.6.0.tar.gz"):
        with pytest.raises(pa.Refused):
            pa.release_files({"files": [odd]}, "sigstore", "4.6.0")


def test_main_refuses_at_once_on_an_unparseable_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    index = {"files": [*FIXTURE["files"], {"filename": "sigstore-4.6.0.zip"}]}
    monkeypatch.setattr(pa, "fetch_json", lambda _u, _a: index)

    def no_sleep(_s: float) -> None:
        raise AssertionError("a refusal must not be retried")

    monkeypatch.setattr(pa.time, "sleep", no_sleep)
    argv = ["--project", "sigstore", "--version", "4.6.0", "--attempts", "3"]
    argv += ["--repository", REPOSITORY, "--workflow", WORKFLOW]
    assert pa.main(argv) == 1
    assert "sigstore-4.6.0.zip" in capsys.readouterr().err


# --- the marketplace pin -----------------------------------------------------------------------


def marketplace(tmp_path: Path, plugins: Any, manifest: Any = "4.6.0") -> Path:
    path = tmp_path / ".claude-plugin" / "marketplace.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"name": "m", "plugins": plugins}), encoding="utf-8")
    if manifest is not None:
        plugin = tmp_path / "plugin" / ".claude-plugin"
        plugin.mkdir(parents=True)
        (plugin / "plugin.json").write_text(json.dumps({"version": manifest}), encoding="utf-8")
    return path


def check_marketplace(
    monkeypatch: pytest.MonkeyPatch, path: Path, files: list[Any], provenance: dict[str, Any]
) -> tuple[int, list[str]]:
    asked: list[str] = []

    def fetch(_project: str, version: str) -> tuple[list[Any], dict[str, Any]]:
        asked.append(version)
        return ([f for f in files if version in f["filename"]], provenance)

    monkeypatch.setattr(pa, "fetch_release", fetch)
    argv = ["--project", "sigstore", "--marketplace", str(path)]
    argv += ["--repository", REPOSITORY, "--workflow", WORKFLOW]
    return int(pa.main(argv)), asked


def test_an_empty_marketplace_has_nothing_to_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, asked = check_marketplace(monkeypatch, marketplace(tmp_path, []), *fixture())
    assert (code, asked) == (0, [])
    assert "marketplace lists no plugin; nothing to check" in capsys.readouterr().out


@pytest.mark.parametrize("pinned_in_entry", [False, True])
def test_a_listed_plugin_pin_must_be_attested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pinned_in_entry: bool
) -> None:
    entry = {"name": "m", "source": "./plugin", **({"version": "4.6.0"} if pinned_in_entry else {})}
    path = marketplace(tmp_path, [entry], manifest="4.6.0")
    files, provenance = fixture()
    assert check_marketplace(monkeypatch, path, files, provenance) == (0, ["4.6.0"])
    del provenance[WHEEL]
    code, _ = check_marketplace(monkeypatch, path, files, provenance)
    assert code == 1


@pytest.mark.parametrize("entry", [{"name": "m"}, {"name": "m", "source": "./plugin"}])
def test_an_entry_version_that_differs_from_the_manifest_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    entry: dict[str, str],
) -> None:
    path = marketplace(tmp_path, [{**entry, "version": "4.6.0"}], manifest="9.9.9")
    assert check_marketplace(monkeypatch, path, *fixture()) == (1, [])
    assert "9.9.9" in capsys.readouterr().err


def test_a_non_local_source_checks_the_entry_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = {"source": "github", "repo": "a/b"}
    path = marketplace(tmp_path, [{"name": "m", "source": source, "version": "4.6.0"}], None)
    assert check_marketplace(monkeypatch, path, *fixture()) == (0, ["4.6.0"])


def test_a_source_outside_the_repository_is_refused_even_with_a_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside" / ".claude-plugin"
    outside.mkdir(parents=True)
    (outside / "plugin.json").write_text('{"version": "4.6.0"}', encoding="utf-8")
    path = marketplace(root, [{"name": "m", "source": "../outside"}], manifest=None)
    assert check_marketplace(monkeypatch, path, *fixture()) == (2, [])
    assert "leaves the repository" in capsys.readouterr().err


def test_a_custom_source_dir_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = marketplace(tmp_path, [{"name": "m", "source": "./other"}], manifest="9.9.9")
    other = tmp_path / "other" / ".claude-plugin"
    other.mkdir(parents=True)
    (other / "plugin.json").write_text('{"version": "4.6.0"}', encoding="utf-8")
    assert check_marketplace(monkeypatch, path, *fixture()) == (0, ["4.6.0"])


def test_the_marketplace_pin_is_checked_against_the_publisher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = marketplace(tmp_path, [{"name": "m", "version": "4.6.0"}])
    files, provenance = fixture()
    provenance[WHEEL]["attestation_bundles"][0]["publisher"]["repository"] = "attacker/x"
    assert check_marketplace(monkeypatch, path, files, provenance)[0] == 1


@pytest.mark.parametrize(
    "plugins",
    [
        {"name": "m"},
        ["not an object"],
        [{"name": "m", "version": 1}],
        [{"name": "m", "version": ""}],
        [{"name": "m", "source": {"source": "github", "repo": "a/b"}}],
        [{"name": "m", "source": "./missing"}],
    ],
)
def test_an_odd_marketplace_cannot_be_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, plugins: Any
) -> None:
    path = marketplace(tmp_path, plugins, manifest=None)
    assert check_marketplace(monkeypatch, path, *fixture()) == (2, [])


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"name": "m"}'])
def test_an_unreadable_marketplace_cannot_be_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    path = tmp_path / ".claude-plugin" / "marketplace.json"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    assert check_marketplace(monkeypatch, path, *fixture()) == (2, [])
    assert check_marketplace(monkeypatch, tmp_path / "missing.json", *fixture()) == (2, [])
