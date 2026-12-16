"""Write generated files to a temporary directory for static tools, refusing unsafe paths."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from app.validation.findings import SourceFile

_SEGMENT = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99}$")  # "." and ".." refused separately
MAX_DEPTH = 4


class UnsafePath(ValueError):
    pass


def check_relative_path(path: str) -> PurePosixPath:
    """Accept only plain relative POSIX paths (no '..', drive letters, backslashes...)."""
    if not path or "\\" in path or "\x00" in path or path.startswith("/"):
        raise UnsafePath(f"Unsafe file path: {path!r}")
    pure = PurePosixPath(path)
    parts = path.split("/")  # raw segments: PurePosixPath would drop "." silently
    if len(parts) > MAX_DEPTH or any(p in {".", ".."} or not _SEGMENT.match(p) for p in parts):
        raise UnsafePath(f"Unsafe file path: {path!r}")
    return pure


@contextmanager
def materialize(files: list[SourceFile]) -> Iterator[Path]:
    """Yield a temp directory holding the files; it is deleted afterwards."""
    with tempfile.TemporaryDirectory(prefix="studio-validate-") as tmp:
        root = Path(tmp).resolve()
        for f in files:
            target = (root / check_relative_path(f.path)).resolve()
            if not target.is_relative_to(root):  # defence in depth
                raise UnsafePath(f"Unsafe file path: {f.path!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f.content, encoding="utf-8", newline="\n")
        yield root
