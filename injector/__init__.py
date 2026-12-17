"""Failure injector for the demo system.

The demo's shared code (config store) lives in demo/common, which is what the
services import as `common`. Put demo/ on the path so the injector uses the
exact same code rather than a copy.
"""

import sys
from pathlib import Path

_DEMO = str(Path(__file__).resolve().parents[1] / "demo")
if _DEMO not in sys.path:
    sys.path.insert(0, _DEMO)
