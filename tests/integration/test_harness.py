"""Docker-free checks of the GreenMail harness helpers."""

from __future__ import annotations

import pytest

from tests.integration.conftest import parse_published_port, project_name


@pytest.mark.parametrize(
    ("output", "port"),
    [
        ("127.0.0.1:49153\n", 49153),
        ("0.0.0.0:3143", 3143),
        ("[::]:49153\n", 49153),
    ],
)
def test_parses_published_port(output: str, port: int) -> None:
    assert parse_published_port(output) == port


@pytest.mark.parametrize("output", ["", "\n", "garbage", "127.0.0.1:", "127.0.0.1:http", "host:0"])
def test_unparseable_port_output_is_an_error(output: str) -> None:
    with pytest.raises(ValueError, match="docker compose port"):
        parse_published_port(output)


def test_project_names_differ_per_call() -> None:
    first, second = project_name(), project_name()
    assert first != second
    assert first.startswith("mailferret-it-")
