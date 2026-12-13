"""Bounded Git identity reads that never depend on subprocess pipes."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path


def read_git(root: Path, *args: str) -> str:
    """Return stdout for one read-only Git command, or an empty string on refusal."""
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=10,
            check=False,
        )
        output.seek(0)
        return output.read().decode("utf-8").rstrip() if result.returncode == 0 else ""
