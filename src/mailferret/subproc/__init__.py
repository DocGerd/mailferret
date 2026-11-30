"""Bounded helper processes (A§1, A§2.1). A leaf: imports nothing from mailferret."""

from mailferret.subproc.bounded import BoundedError, BoundedResult, run_bounded
from mailferret.subproc.jobobject import JobObject
from mailferret.subproc.launch import isolated_module_argv

__all__ = ["BoundedError", "BoundedResult", "JobObject", "isolated_module_argv", "run_bounded"]
