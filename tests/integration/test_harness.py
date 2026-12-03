"""Docker-free checks of the GreenMail harness helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.integration.conftest import (
    STALE_AFTER,
    parse_published_port,
    project_name,
    stale_projects,
)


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


def test_stale_projects_keeps_only_old_harness_named_ones() -> None:
    now = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
    old = (now - STALE_AFTER - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    fresh = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
    listing = "\n".join(
        [
            f"mailferret-it-0123abcd {old}",
            f"mailferret-it-4567abcd {fresh}",
            f"mailferret-it-0123abcd-extra {old}",
            f"other-project {old}",
            "mailferret-it-89abcdef not-a-date",
            "",
        ]
    )
    assert stale_projects(listing, now) == {"mailferret-it-0123abcd"}


def test_stale_projects_keeps_a_project_with_any_fresh_or_unreadable_container() -> None:
    now = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
    old = (now - STALE_AFTER - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    listing = "\n".join(
        [
            f"mailferret-it-0123abcd {old}",
            f"mailferret-it-0123abcd {fresh}",
            f"mailferret-it-4567abcd {old}",
            "mailferret-it-4567abcd garbled",
            f"mailferret-it-89abcdef {old}",
        ]
    )
    assert stale_projects(listing, now) == {"mailferret-it-89abcdef"}


def test_stale_projects_reads_the_zone_of_the_timestamp() -> None:
    now = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
    listing = (
        "mailferret-it-0123abcd 2030-01-01T13:30:00+02:00\n"
        "mailferret-it-4567abcd 2030-01-01T10:30:00+00:00"
    )
    assert stale_projects(listing, now) == {"mailferret-it-4567abcd"}
