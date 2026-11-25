"""Safe ZIP extraction for untrusted archives.

Rejects absolute paths, drive letters, parent traversal, symlinks, device names,
oversized members and zip bombs. Writes only below the given destination.

Usage:  python -I tools/safe_extract.py <archive.zip> <destination-dir>
"""
from __future__ import annotations

import hashlib
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath

MAX_MEMBERS = 2000
MAX_MEMBER_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_RATIO = 200
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class UnsafeArchiveError(Exception):
    pass


def _check_member(info: zipfile.ZipInfo) -> PurePosixPath:
    name = info.filename
    if "\\" in name or "\x00" in name:
        raise UnsafeArchiveError(f"backslash or NUL in member name: {name!r}")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise UnsafeArchiveError(f"absolute path: {name!r}")
    path = PurePosixPath(name)
    for part in path.parts:
        if part in ("..", "."):
            raise UnsafeArchiveError(f"path traversal: {name!r}")
        if part.split(".")[0].lower() in WINDOWS_RESERVED or part.endswith((" ", ".")):
            raise UnsafeArchiveError(f"reserved or malformed Windows name: {name!r}")
    # Type bits may be absent (permission-only modes such as 0o600); reject only explicit non-regular types.
    file_type = stat.S_IFMT((info.external_attr >> 16) & 0xFFFF)
    if file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
        raise UnsafeArchiveError(f"not a regular file or directory (symlink/device): {name!r}")
    if info.file_size > MAX_MEMBER_BYTES:
        raise UnsafeArchiveError(f"member too large: {name!r}")
    if info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
        raise UnsafeArchiveError(f"suspicious compression ratio: {name!r}")
    return path


def safe_extract(archive: Path, dest: Path) -> list[tuple[str, int, str]]:
    dest = dest.resolve()
    if dest.exists() and any(dest.iterdir()):
        raise UnsafeArchiveError(f"destination is not empty: {dest}")
    written: list[tuple[str, int, str]] = []
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise UnsafeArchiveError("too many members")
        if sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
            raise UnsafeArchiveError("archive too large when extracted")
        plan = [(i, _check_member(i)) for i in infos]  # validate everything before writing anything
        dest.mkdir(parents=True, exist_ok=True)
        for info, rel in plan:
            target = (dest / Path(*rel.parts)).resolve()
            if target != dest and dest not in target.parents:
                raise UnsafeArchiveError(f"escapes destination: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            data = zf.read(info)
            if len(data) != info.file_size:
                raise UnsafeArchiveError(f"size mismatch: {info.filename!r}")
            target.write_bytes(data)
            written.append((rel.as_posix(), len(data), hashlib.sha256(data).hexdigest()))
    return written


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    try:
        files = safe_extract(Path(argv[1]), Path(argv[2]))
    except (UnsafeArchiveError, zipfile.BadZipFile, OSError) as exc:
        print(f"REJECTED: {exc}", file=sys.stderr)
        return 1
    for name, size, digest in files:
        print(f"{digest}  {size:>8}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
