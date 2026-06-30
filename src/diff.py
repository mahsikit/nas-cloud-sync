"""
diff.py — change-detection rules per requirement §3.

Compares the current NAS file list against the last-known state
(loaded from the File Tracker tab) and assigns a SyncAction to each file.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, List

from .nas import NASFile


class SyncAction(str, Enum):
    NEW = "New"
    UPDATED = "Updated"
    UNCHANGED = "Unchanged"
    DELETED = "Deleted"


@dataclass
class DiffResult:
    file: NASFile
    action: SyncAction
    # The Drive file ID from the previous tracker entry (set for UPDATED files)
    existing_drive_file_id: str = ""
    # Drive webViewLink from the previous entry (set for UPDATED files)
    existing_drive_link: str = ""


# Type alias: the state dict from sheets.py is keyed by nas_path (str)
# and each value is a dict of column-name → value.
TrackerState = Dict[str, Dict[str, str]]


def _fmt_dt(dt) -> str:
    """Serialise a datetime to ISO-8601 string for comparison (UTC, second precision)."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_diff(nas_files: list[NASFile], tracker: TrackerState) -> list[DiffResult]:
    """
    Apply the detection rules and return one DiffResult per NAS file.

    Rules (from requirement §3):
    0. Path known but _drive_file_id is blank → New  (tracked but never uploaded)
    1. Path not in tracker                    → New
    2. Path known; Modified At differs        → Updated
    3. Path known; Created By differs         → Updated  (edge-case: file replaced)
    4. Path known; all metadata unchanged     → Unchanged (skip upload)

    Files with the same dates but different names are treated as distinct
    new files (covered by rule 1 — they have a different nas_path key).
    """
    results: list[DiffResult] = []

    for f in nas_files:
        key = f.nas_path
        prev = tracker.get(key)

        if prev is None:
            # Rule 1 — brand-new file
            results.append(DiffResult(file=f, action=SyncAction.NEW))
            continue

        if not prev.get("_drive_file_id", ""):
            # Rule 0 — in tracker but never actually uploaded (e.g. run died mid-way
            # after a checkpoint write but before the upload completed)
            results.append(DiffResult(file=f, action=SyncAction.NEW))
            continue

        prev_modified_at = prev.get("Last Modified At", "")
        prev_created_by = prev.get("Created By", "")
        curr_modified_at = _fmt_dt(f.modified_at)

        if curr_modified_at != prev_modified_at:
            # Rule 2 — timestamp changed → treat as Updated
            results.append(
                DiffResult(
                    file=f,
                    action=SyncAction.UPDATED,
                    existing_drive_file_id=prev.get("_drive_file_id", ""),
                    existing_drive_link=prev.get("Google Drive Link", ""),
                )
            )
        elif f.created_by and prev_created_by and f.created_by != prev_created_by:
            # Rule 3 — owner/creator changed (edge case)
            results.append(
                DiffResult(
                    file=f,
                    action=SyncAction.UPDATED,
                    existing_drive_file_id=prev.get("_drive_file_id", ""),
                    existing_drive_link=prev.get("Google Drive Link", ""),
                )
            )
        else:
            # Rule 4 — nothing changed, skip
            results.append(DiffResult(file=f, action=SyncAction.UNCHANGED))

    return results


def is_upload_candidate(f: NASFile, tracker: TrackerState) -> bool:
    """
    Return True if the file is New or Updated (needs uploading).

    Used during the NAS walk to count how many upload-worthy files have been
    found so far, so --max-files stops the walk after N *uploads* rather than
    N total files (which would stall once already-synced files fill the quota).

    Note: Rule 3 (created_by changed) cannot trigger here because DSM owner
    lookup hasn't run yet — f.created_by is always empty at walk time.
    """
    prev = tracker.get(f.nas_path)
    if prev is None:
        return True  # Rule 1: New
    if not prev.get("_drive_file_id", ""):
        return True  # Rule 0: tracked but never uploaded
    return _fmt_dt(f.modified_at) != prev.get("Last Modified At", "")  # Rule 2: Updated


def find_deleted(nas_files: list[NASFile], tracker: TrackerState) -> List[Dict]:
    """
    Return tracker value-dicts for files that were previously tracked but no
    longer appear on the NAS.

    Each returned dict is the raw tracker row (columns: NAS Path, File Name,
    Subfolder, Google Drive Link, _drive_file_id, Last Modified By, Changed At,
    Status, etc.) — exactly as loaded by sheets.load_tracker().

    Drive copies are never deleted; Drive acts as an archive.  Only the File
    Tracker row status and the Sync Log audit trail are updated.
    """
    current_paths = {f.nas_path for f in nas_files}
    return [
        row
        for nas_path, row in tracker.items()
        if nas_path not in current_paths
    ]
