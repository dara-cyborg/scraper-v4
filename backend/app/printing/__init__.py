"""Load FriBidi before Pillow checks complex shaping support on Windows."""

import sys
from pathlib import Path

if sys.platform == "win32":
    import ctypes

    runtime = Path(sys.prefix) / "Scripts" / "libfribidi-0.dll"
    if runtime.exists():
        _fribidi = ctypes.CDLL(str(runtime))
