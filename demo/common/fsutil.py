"""Atomic file writes that also work on Windows.

On Windows, os.replace fails with PermissionError (WinError 5) while another
process has the target open. With Docker Desktop that happens all the time: the
services re-read their config through the bind mount every second. The usual
fix is to retry for a moment; if the file stays locked, write it in place
(readers already keep their last good copy when they see a half-written file).
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

RETRIES = 40
RETRY_SLEEP_S = 0.05  # 40 x 50 ms = up to 2 s


def replace_with_retry(tmp: str | Path, path: str | Path, sleep=time.sleep) -> None:
    for attempt in range(RETRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == RETRIES - 1:
                break
            sleep(RETRY_SLEEP_S)
    # Still locked: fall back to an in-place write, then drop the temp file.
    Path(path).write_bytes(Path(tmp).read_bytes())
    Path(tmp).unlink(missing_ok=True)


def atomic_write_text(path: str | Path, text: str, mode: int = 0o644) -> bool:
    """Write text to path atomically. Returns False (and writes nothing) if the file
    already holds exactly this text, which also avoids needless writes on Windows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)  # mkstemp makes it owner-only; containers may run as another user
        replace_with_retry(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True
