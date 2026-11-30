"""Throwaway TLS material, generated per test run with the openssl CLI."""

from __future__ import annotations

import ipaddress
import os
import re
import secrets
import shutil
import ssl
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_NAMES = ("127.0.0.1", "localhost")
DEFAULT_COMMON_NAME = "mailferret test certificate"
_CN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]*")
_DNS_RE = re.compile(r"[A-Za-z0-9*]([A-Za-z0-9.*-]*[A-Za-z0-9])?")

_BACKDATE = timedelta(days=1)
_VALIDITY = timedelta(days=2)

_CONFIG = """\
[req]
distinguished_name = dn
prompt = no
[dn]
CN = {cn}
[ca]
default_ca = test_ca
[test_ca]
database = index.txt
new_certs_dir = .
serial = serial
default_md = sha256
policy = policy_anything
unique_subject = no
[policy_anything]
commonName = supplied
[ext]
subjectAltName = {san}
basicConstraints = critical, CA:TRUE
keyUsage = critical, digitalSignature, keyCertSign
"""


def _san_entry(name: str) -> str:
    if "%" in name or "," in name or not name.isprintable():
        raise ValueError(f"invalid certificate name: {name!r}")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        if not _DNS_RE.fullmatch(name):
            raise ValueError(f"invalid certificate name: {name!r}") from None
        return f"DNS:{name}"
    return f"IP:{name}"


class OpensslUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class TlsMaterial:
    cert_file: Path
    key_file: Path

    def server_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.cert_file, self.key_file)
        return ctx

    def client_context(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(self.cert_file))


def _find_openssl() -> str:
    found = shutil.which("openssl")
    if found:
        return found
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            candidate = Path(git).resolve().parents[1] / "usr" / "bin" / "openssl.exe"
            if candidate.exists():
                return str(candidate)
    raise OpensslUnavailable("openssl CLI not found")


def _utc_time(moment: datetime) -> str:
    return moment.strftime("%y%m%d%H%M%SZ")


def _run(openssl: str, *args: str | Path, cwd: Path | None = None) -> None:
    subprocess.run(  # noqa: S603
        [openssl, *map(str, args)], check=True, capture_output=True, timeout=60, cwd=cwd
    )


def make_tls_material(
    directory: Path,
    names: Sequence[str] = DEFAULT_NAMES,
    common_name: str = DEFAULT_COMMON_NAME,
) -> TlsMaterial:
    """Self-signed cert whose SAN lists `names` (its CN is not a host name); trusted as a CA."""
    if not names:
        raise ValueError("names must not be empty")
    if not _CN_RE.fullmatch(common_name):
        raise ValueError(f"invalid common name: {common_name!r}")
    directory = directory.resolve()
    san = ", ".join(_san_entry(name) for name in names)
    openssl = _find_openssl()
    config = directory / "openssl.cnf"
    (directory / "index.txt").write_text("")
    (directory / "serial").write_text(secrets.token_hex(16) + "\n")
    config.write_text(_CONFIG.format(san=san, cn=common_name))
    cert, key, csr = directory / "cert.pem", directory / "key.pem", directory / "cert.csr"
    now = datetime.now(UTC)
    _run(
        openssl,
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        key,
        "-out",
        csr,
        "-config",
        config,
    )
    # `req -x509 -days` stamps the CLI's own clock as notBefore, which can run ahead of ours.
    _run(
        openssl,
        *("ca", "-selfsign", "-batch", "-notext", "-config", config, "-extensions", "ext"),
        *("-keyfile", key, "-in", csr, "-out", cert),
        *("-startdate", _utc_time(now - _BACKDATE), "-enddate", _utc_time(now + _VALIDITY)),
        cwd=directory,
    )
    return TlsMaterial(cert, key)
