"""Create files that only the bridge user can read."""

from __future__ import annotations

import os
import stat
from pathlib import Path


def ensure_private_file(path: Path) -> None:
    """Create ``path`` as a private regular file, or tighten an existing one to 0600.

    ``O_NOFOLLOW`` refuses a symlink planted at the path; ``O_NOCTTY`` and the
    regular-file check refuse devices and FIFOs.
    """
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NOCTTY
    fd = os.open(path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{path.name} is not a regular file")
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
