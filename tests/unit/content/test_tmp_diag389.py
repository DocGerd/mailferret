# ruff: noqa
from __future__ import annotations

import subprocess
import sys
import sysconfig

from mailferret.content.pdf_host import worker_argv
from mailferret.limits import MIB, Limits
from tests.fixtures import generators

PROBE = r"""
import sys, resource, traceback
def vm(key='VmSize'):
    for line in open('/proc/self/status'):
        if line.startswith(key):
            return int(line.split()[1]) * 1024
base = vm()
print('base VmSize MiB', base >> 20, 'peak', vm('VmPeak') >> 20)
hard = resource.getrlimit(resource.RLIMIT_AS)[1]
for extra in (0, 128, 512):
    pass
extra = int(sys.argv[1]) if len(sys.argv) > 1 else 512
resource.setrlimit(resource.RLIMIT_AS, (base + extra * 1048576, hard))
try:
    import io
    from mailferret.content import pdf_worker
    from mailferret.content.pdf_worker import WorkerLimits
    from tests.fixtures import generators
    out = pdf_worker.extract(generators.plain_pdf(), WorkerLimits(10, 10000, 1 << 20, 1 << 29, 1 << 24))
    print('extract', out)
    print('after extract VmSize MiB', vm() >> 20, 'peak', vm('VmPeak') >> 20)
except BaseException as e:
    print('FAIL', repr(e)[:300])
for mib in (64, 256, 400, 768):
    try:
        x = bytearray(mib * 1048576)
        for i in range(0, len(x), 4096):
            x[i] = 1
        print('alloc', mib, 'ok', 'VmSize', vm() >> 20)
        del x
    except BaseException as e:
        print('alloc', mib, 'fail', repr(e))
"""


def run(argv: list[str], data: bytes = b"") -> str:
    p = subprocess.run(argv, input=data, capture_output=True, timeout=60, check=False)
    return f"rc={p.returncode}\nSTDOUT={p.stdout[:1500]!r}\nSTDERR={p.stderr[-2500:].decode(errors='replace')}"


def with_mem(n: int) -> list[str]:
    argv = worker_argv(Limits())
    argv[argv.index("--memory") + 1] = str(n)
    return argv


def test_diag389() -> None:
    pdf = generators.plain_pdf()
    parts = []
    for extra in ("0", "128", "512"):
        parts.append(f"== probe extra={extra} ==\n" + run([sys.executable, "-c", PROBE, extra]))
    parts.append("== worker default ==\n" + run(worker_argv(Limits()), pdf))
    parts.append("== worker 4096MiB ==\n" + run(with_mem(4096 * MIB), pdf))
    parts.append("== worker 16GiB ==\n" + run(with_mem(16384 * MIB), pdf))
    code = (
        "import sys\nfrom mailferret.content import pdf_worker as w\n"
        "from mailferret.content.pdf_worker import WorkerLimits\n"
        "import mailferret.limits as L\n"
        "sys.stdout.buffer.write(w.extract(sys.stdin.buffer.read(), "
        "WorkerLimits(10, 10000, 1<<20, 1<<29, 1<<24), memory_capped=True))\n"
    )
    parts.append("== extract, no rlimit ==\n" + run([sys.executable, "-I", "-c", code], pdf))
    print("\n".join(parts))
    if not sysconfig.get_config_var("Py_GIL_DISABLED"):
        return
    raise AssertionError("DIAG389\n" + "\n".join(parts))
