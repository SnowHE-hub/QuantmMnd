"""Load the read-only T-052 simulator from the T-035 checkout for review tests.

The tests in this directory review ``quantmind/line_a/sim_account.py`` in
``~/projects/qm-t035``.  That checkout is read-only for this task; the module
is imported from there, not copied into qm-dsh.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

T035 = Path(os.environ.get("QM_T035_REPO", "/home/lenovo/projects/qm-t035")).resolve()


def _prepare() -> None:
    target = T035 / "quantmind" / "line_a" / "sim_account.py"
    if not target.is_file():
        raise RuntimeError(f"T-035 simulator not found: {target}")
    sys.path.insert(0, str(T035))
    # A pytest run from qm-dsh may already have imported qm-dsh's quantmind
    # package.  Drop it so the reviewed file and its dependencies come from
    # T-035 and not from this checkout.
    for name in [m for m in list(sys.modules) if m == "quantmind" or m.startswith("quantmind.")]:
        del sys.modules[name]
    import quantmind  # noqa: PLC0415
    got = Path(quantmind.__file__).resolve()
    if T035 not in got.parents:
        raise RuntimeError(f"quantmind imported from {got}; expected a path under {T035}")


_prepare()
