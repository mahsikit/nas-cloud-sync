"""
nas.py — SMB access via smbprotocol (no OS mount required).

Walks the target share recursively and yields NASFile objects describing
each file's metadata.  File bytes are read on-demand via read_file().
"""

from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Generator

import smbclient
import smbclient.path
from smbclient import open_file, scandir, register_session
from smbclient._os import SMBStatResult

log = logging.getLogger(__name__)


@dataclass
class NASFile:
    """All metadata we capture for a single file on the NAS."""

    name: str                      # e.g. "report.xlsx"
    subfolder: str                 # relative subfolder path from the root watched folder
    nas_path: str                  # full UNC path:  \\host\share\folder\sub\file.xlsx
    created_at: datetime           # SMB CreationTime (UTC)
    modified_at: datetime          # SMB LastWriteTime (UTC)
    size_bytes: int
    owner_sid: str = ""            # populated by metadata.py best-effort
    created_by: str = ""           # resolved in metadata.py
    modified_by: str = ""          # resolved in metadata.py


def _unc(host: str, share: str, *parts: str) -> str:
    """Build a UNC path: \\\\host\\share\\part1\\part2. Empty parts are skipped."""
    path = f"\\\\{host}\\{share}"
    for part in parts:
        if part:
            path += "\\" + part.replace("/", "\\")
    return path


def _to_utc(dt) -> datetime:
    """Ensure datetime is UTC-aware. Handles both datetime objects and float Unix timestamps."""
    if isinstance(dt, (int, float)):
        return datetime.fromtimestamp(dt, tz=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def connect(host: str, share: str, username: str, password: str) -> None:
    """Register an SMB session.  Safe to call multiple times (smbclient dedupes)."""
    register_session(host, username=username, password=password)
    log.info("SMB session registered to \\\\%s\\%s", host, share)


def preflight(host: str, share: str, folder: str) -> None:
    """
    Verify that the share + folder are reachable.
    Raises RuntimeError with a human-readable message on failure.
    """
    root_unc = _unc(host, share, folder)
    try:
        list(scandir(root_unc))
        log.info("Preflight OK — reachable: %s", root_unc)
    except Exception as exc:
        raise RuntimeError(
            f"Cannot reach NAS path '{root_unc}': {exc}\n"
            "Check: NAS_HOST, NAS_SHARE, NAS_FOLDER, credentials, and network routing."
        ) from exc


def walk(
    host: str,
    share: str,
    folder: str,
) -> Generator[NASFile, None, None]:
    """
    Recursively walk the share, yielding one NASFile per file found.
    Directories are traversed but not yielded.
    """
    root_unc = _unc(host, share, folder)
    yield from _walk_dir(host, share, root_unc, relative_prefix="")


def _walk_dir(
    host: str,
    share: str,
    dir_unc: str,
    relative_prefix: str,
) -> Generator[NASFile, None, None]:
    try:
        entries = list(scandir(dir_unc))
    except Exception as exc:
        log.warning("Cannot list directory '%s': %s", dir_unc, exc)
        return

    for entry in entries:
        entry_unc = f"{dir_unc}\\{entry.name}"
        relative_path = f"{relative_prefix}\\{entry.name}".lstrip("\\")

        if entry.is_dir(follow_symlinks=False):
            # Skip Synology recycle bin and other system directories
            if entry.name in ("#recycle", "@eaDir", ".@__thumb"):
                continue
            yield from _walk_dir(host, share, entry_unc, relative_path)
        elif entry.is_file(follow_symlinks=False):
            # Skip OS/system metadata files
            if entry.name in (".DS_Store", "Thumbs.db", "desktop.ini", "._.DS_Store"):
                continue
            try:
                stat: SMBStatResult = entry.stat()
                # Compute the subfolder (directory part of the relative path)
                parts = relative_path.replace("\\", "/").split("/")
                subfolder = "/".join(parts[:-1]) if len(parts) > 1 else ""

                yield NASFile(
                    name=entry.name,
                    subfolder=subfolder,
                    nas_path=entry_unc,
                    created_at=_to_utc(stat.st_ctime),  # SMB CreationTime
                    modified_at=_to_utc(stat.st_mtime),  # SMB LastWriteTime
                    size_bytes=stat.st_size,
                )
            except Exception as exc:
                log.warning("Cannot stat '%s': %s", entry_unc, exc)


_STREAM_CHUNK = 4 * 1024 * 1024   # 4 MB — SMB read chunk size
_LOG_EVERY    = 50 * 1024 * 1024  # log progress every 50 MB to prevent runner no-output timeout


def download_to_temp(nas_path: str) -> str:
    """
    Stream a NAS file to a temporary file on disk and return its path.

    Uses fixed-size reads so that arbitrarily large files (GB-scale videos)
    never require holding the full content in RAM — only one chunk at a time.
    Progress is logged every 50 MB so the CI runner's no-output watchdog does
    not kill the job during long downloads.
    The caller is responsible for deleting the temp file when done.
    """
    fd, tmp_path = tempfile.mkstemp(prefix="nas_sync_")
    try:
        downloaded = 0
        next_log = _LOG_EVERY
        with open_file(nas_path, mode="rb") as src, os.fdopen(fd, "wb") as dst:
            while True:
                chunk = src.read(_STREAM_CHUNK)
                if not chunk:
                    break
                dst.write(chunk)
                downloaded += len(chunk)
                if downloaded >= next_log:
                    log.info("  downloading ... %.0f MB — %s", downloaded / 1_048_576, nas_path)
                    next_log += _LOG_EVERY
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return tmp_path


def read_file(nas_path: str) -> bytes:
    """Read and return the full contents of a file from the NAS (small files only).

    For files that may be large (e.g. videos), use download_to_temp() instead
    to avoid loading the entire file into memory.
    """
    with open_file(nas_path, mode="rb") as fh:
        return fh.read()
