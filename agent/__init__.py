"""The SRE agent.

It shares the demo's config-store code (demo/common/config.py) so that a
rollback uses exactly the same versioning logic as a deploy. Put demo/ on the
path, the same way the injector does.
"""

import sys
from pathlib import Path

_DEMO = str(Path(__file__).resolve().parents[1] / "demo")
if _DEMO not in sys.path:
    sys.path.insert(0, _DEMO)
