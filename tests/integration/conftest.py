from __future__ import annotations

import imaplib
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mailferret.imap import build_context
from tests.fixtures.corpus import Fixture, committed
from tests.support.imap_fake import OpensslUnavailable, make_tls_material

COMPOSE_FILE = Path(__file__).parent / "docker-compose.yml"
HOST = "127.0.0.1"
KEYSTORE_PASSWORD = "throwaway-keystore"  # noqa: S105  # pii-check: ignore
ACCOUNTS = {"alice@example.com": "pw-a", "bob@example.com": "pw-b"}
READY_TIMEOUT = 90.0


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "integration: needs Docker and the GreenMail container")
    config.addinivalue_line(
        "markers", "xdist_group(name): run in one xdist worker; registered for -p no:xdist"
    )


GREENMAIL_GROUP = "greenmail"


@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> Iterator[None]:
    integration = [i for i in items if Path(str(i.fspath)).parent == Path(__file__).parent]
    for item in integration:
        item.add_marker(pytest.mark.integration)
        # One xdist worker owns the container: avoids a JVM per worker.
        item.add_marker(pytest.mark.xdist_group(GREENMAIL_GROUP))
    yield
    if config.getoption("loadgroup", False):
        # pytest 9.2 reads the node id from `_id`; xdist 3.8 writes the group suffix to `_nodeid`.
        for item in integration:
            if not item.nodeid.endswith(f"@{GREENMAIL_GROUP}"):
                item._id = type(item._id).parse(f"{item.nodeid}@{GREENMAIL_GROUP}")  # type: ignore[attr-defined]
            assert item.nodeid.endswith(f"@{GREENMAIL_GROUP}"), item.nodeid


def _unavailable(reason: str) -> None:
    # Linux CI runners ship Docker, so a gap there is a failure, not a skip.
    if os.environ.get("CI") and sys.platform == "linux":
        pytest.fail(reason)
    pytest.skip(reason)


@dataclass(frozen=True)
class Greenmail:
    ca_file: Path
    imap_port: int
    imaps_port: int
    plain_port: int

    def connect(self, account: str | None = None, *, trusted: bool = True) -> imaplib.IMAP4_SSL:
        context = build_context(self.ca_file if trusted else None)
        conn = imaplib.IMAP4_SSL(HOST, self.imaps_port, ssl_context=context, timeout=10)
        if account is not None:
            conn.login(account, ACCOUNTS[account])
        return conn


PROJECT_RE = re.compile(r"mailferret-it-[0-9a-f]{8}")
HARNESS_LABEL = "io.mailferret.harness=integration"
STALE_AFTER = timedelta(hours=1)


def project_name() -> str:
    return f"mailferret-it-{uuid.uuid4().hex[:8]}"


_CREATED_RE = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)")


def _created(text: str) -> datetime | None:
    m = _CREATED_RE.fullmatch(text.strip())
    if m is None:
        return None
    try:
        when = datetime.fromisoformat(m[1] + ("+00:00" if m[2] == "Z" else m[2]))
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


def stale_projects(listing: str, now: datetime) -> set[str]:
    """Harness projects whose every container is older than STALE_AFTER.

    Input is `<project> <RFC 3339 created>` lines. A project with a fresh or unreadable
    container may belong to a concurrent run and is kept.
    """
    old: set[str] = set()
    keep: set[str] = set()
    for line in listing.splitlines():
        project, _, created = line.partition(" ")
        if not PROJECT_RE.fullmatch(project):
            continue
        when = _created(created)
        if when is not None and now - when > STALE_AFTER:
            old.add(project)
        else:
            keep.add(project)
    return old - keep


def _docker(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _remove_stale_projects(env: dict[str, str]) -> None:
    """A killed run never reaches `down`: sweep old containers carrying the harness label."""
    ids = _docker("ps", "-aq", "--filter", f"label={HARNESS_LABEL}").stdout.split()
    if not ids:
        return
    listing = _docker(
        "inspect",
        "-f",
        '{{index .Config.Labels "com.docker.compose.project"}} {{.Created}}',
        *ids,
    ).stdout
    for project in sorted(stale_projects(listing, datetime.now(UTC))):
        _compose(project, env, "down", "-v")


def parse_published_port(output: str) -> int:
    """The host port from `docker compose port` output such as `127.0.0.1:49153` or `[::]:49153`."""
    _, sep, port = output.strip().rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"unexpected `docker compose port` output: {output.strip()[:100]!r}")
    return int(port)


def _compose(project: str, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["docker", "compose", "-p", project, "-f", str(COMPOSE_FILE), *args],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _published_port(
    project: str, env: dict[str, str], container_port: int, service: str = "greenmail"
) -> int:
    result = _compose(project, env, "port", service, str(container_port))
    if result.returncode != 0:
        raise RuntimeError(f"docker compose port failed: {result.stderr.strip()[-300:]}")
    return parse_published_port(result.stdout)


def _wait_ready(greenmail: Greenmail) -> None:
    deadline = time.monotonic() + READY_TIMEOUT
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            greenmail.connect().logout()
            return
        except ssl.SSLCertVerificationError:
            raise
        except (OSError, imaplib.IMAP4.error) as exc:
            last = exc
            time.sleep(1)
    raise RuntimeError(f"GreenMail not ready: {last!r}")


def _wait_plain_ready(port: int) -> None:
    deadline = time.monotonic() + READY_TIMEOUT
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            imaplib.IMAP4(HOST, port, timeout=10).logout()
            return
        except (OSError, imaplib.IMAP4.error) as exc:
            last = exc
            time.sleep(1)
    raise RuntimeError(f"GreenMail (no STARTTLS) not ready: {last!r}")


def seed(greenmail: Greenmail, account: str, messages: list[Fixture]) -> None:
    conn = greenmail.connect(account)
    try:
        for message in messages:
            status, _ = conn.append("INBOX", "", None, message.raw)  # type: ignore[arg-type]
            assert status == "OK", message.name
    finally:
        conn.logout()


@pytest.fixture(scope="session")
def greenmail(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Greenmail]:
    if os.environ.get("PYTEST_XDIST_WORKER") and not request.config.getoption("loadgroup", False):
        pytest.fail("the GreenMail container needs `--dist loadgroup` under xdist")
    if shutil.which("docker") is None:
        _unavailable("docker CLI not available")
    probe = subprocess.run(
        ["docker", "info"],  # noqa: S607
        capture_output=True,
        timeout=60,
        check=False,
    )
    if probe.returncode != 0:
        _unavailable("docker daemon not available")
    certs = tmp_path_factory.mktemp("greenmail-certs")
    try:
        material = make_tls_material(certs, ("localhost", "127.0.0.1"))
    except OpensslUnavailable:
        _unavailable("openssl CLI not available")
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "openssl",
            "pkcs12",
            "-export",
            "-in",
            str(material.cert_file),
            "-inkey",
            str(material.key_file),
            "-out",
            str(certs / "greenmail.p12"),
            "-passout",
            f"pass:{KEYSTORE_PASSWORD}",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    material.key_file.unlink()
    # The container user must read the keystore through the read-only mount.
    certs.chmod(0o755)
    (certs / "greenmail.p12").chmod(0o644)
    material.cert_file.chmod(0o644)

    env = {**os.environ, "CERTS_DIR": str(certs), "KEYSTORE_PASSWORD": KEYSTORE_PASSWORD}
    project = project_name()
    _remove_stale_projects(env)
    try:
        up = _compose(project, env, "up", "-d")
        if up.returncode != 0:
            _unavailable(f"docker compose up failed: {up.stderr.strip()[-300:]}")
        instance = Greenmail(
            ca_file=material.cert_file,
            imap_port=_published_port(project, env, 3143),
            imaps_port=_published_port(project, env, 3993),
            plain_port=_published_port(project, env, 3143, "greenmail-plain"),
        )
        _wait_ready(instance)
        _wait_plain_ready(instance.plain_port)
        seed(instance, "alice@example.com", committed())
        yield instance
    finally:
        _compose(project, env, "down", "-v")
