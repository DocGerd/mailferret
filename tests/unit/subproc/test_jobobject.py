from __future__ import annotations

import types

import pytest

from mailferret.subproc import JobObject, job_memory_cap_unavailable, jobobject


class _Job(JobObject):
    def __init__(self) -> None:
        super().__init__(None)
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def _as_windows(monkeypatch: pytest.MonkeyPatch, job: JobObject | Exception | None) -> None:
    def create(cls: object, memory: int | None = None) -> JobObject | None:
        if isinstance(job, Exception):
            raise job
        return job

    monkeypatch.setattr(jobobject, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(JobObject, "create", classmethod(create))


def test_the_job_memory_cap_is_never_unavailable_off_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobobject, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(JobObject, "create", classmethod(lambda cls, memory=None: None))
    assert not job_memory_cap_unavailable(1 << 20)


@pytest.mark.parametrize("job", [None, OSError("job")])
def test_a_missing_job_object_makes_the_memory_cap_unavailable(
    monkeypatch: pytest.MonkeyPatch, job: JobObject | Exception | None
) -> None:
    _as_windows(monkeypatch, job)
    assert job_memory_cap_unavailable(1 << 20)


def test_a_probe_job_object_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _Job()
    _as_windows(monkeypatch, job)
    assert not job_memory_cap_unavailable(1 << 20)
    assert job.closed == 1
