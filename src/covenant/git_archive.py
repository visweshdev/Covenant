"""Extract data from a Git archive into a dedicated working directory."""

from __future__ import annotations

import io
import os
import shutil
import sys
import tarfile
from pathlib import Path


def win_long_path(path: Path) -> Path:
    raw = os.path.normpath(str(path.resolve()))
    if sys.platform != "win32" or raw.startswith("\\\\?\\"):
        return Path(raw)
    if raw.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + raw[2:])
    return Path("\\\\?\\" + raw)


def extract_git_archive(data: bytes, destination: Path) -> None:
    root = destination.resolve()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        if sys.platform != "win32" and hasattr(tarfile, "data_filter"):
            archive.extractall(root, filter="data")
            return

        # On Windows (for paths > 260 chars with `\\?\`, which rejects `/` separators) and early
        # Python 3.11 builds without `data_filter`, materialize regular files and directories safely.
        data_filter = getattr(tarfile, "data_filter", None)
        for member in archive:
            if data_filter is not None:
                member = data_filter(member, str(root))
            parts = [p for p in member.name.replace("\\", "/").split("/") if p and p != "."]
            if any(p == ".." for p in parts):
                raise ValueError(f"unsupported entry in Git archive: {member.name!r}")
            target = root.joinpath(*parts)
            if not target.is_relative_to(root) or not (member.isfile() or member.isdir()):
                if data_filter is not None and (member.issym() or member.islnk()):
                    continue
                raise ValueError(f"unsupported entry in Git archive: {member.name!r}")
            fs_target = win_long_path(target)
            if member.isdir():
                fs_target.mkdir(parents=True, exist_ok=True)
                continue
            source = archive.extractfile(member)
            if source is None:
                raise ValueError(f"missing data in Git archive: {member.name!r}")
            fs_target.parent.mkdir(parents=True, exist_ok=True)
            with source, fs_target.open("wb") as out:
                shutil.copyfileobj(source, out)
            fs_target.chmod(0o755 if member.mode & 0o111 else 0o644)
