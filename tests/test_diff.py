"""
tests/test_diff.py — unit tests for diff.compute_diff and diff.find_deleted.

All tests are pure / offline — no NAS, Drive, or Sheets calls.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.diff import SyncAction, compute_diff, find_deleted
from src.nas import NASFile


# ── helpers ────────────────────────────────────────────────────────────────────

def _dt(ts: str) -> datetime:
    """Parse an ISO-8601 UTC string into an aware datetime."""
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _file(
    name: str = "report.xlsx",
    subfolder: str = "2024/January",
    nas_path: str | None = None,
    modified_at: str = "2024-01-15T08:00:00Z",
    created_at: str = "2024-01-01T00:00:00Z",
    created_by: str = "jsmith",
    size_bytes: int = 1024,
) -> NASFile:
    return NASFile(
        name=name,
        subfolder=subfolder,
        nas_path=nas_path or f"\\\\nas\\share\\{subfolder}\\{name}",
        created_at=_dt(created_at),
        modified_at=_dt(modified_at),
        size_bytes=size_bytes,
        created_by=created_by,
    )


def _tracker_row(
    nas_path: str,
    modified_at: str = "2024-01-15T08:00:00Z",
    created_by: str = "jsmith",
    drive_file_id: str = "drive-abc-123",
    drive_link: str = "https://drive.google.com/file/abc",
    status: str = "Unchanged",
) -> dict:
    return {
        "NAS Path": nas_path,
        "Last Modified At": modified_at,
        "Created By": created_by,
        "_drive_file_id": drive_file_id,
        "Google Drive Link": drive_link,
        "Status": status,
    }


# ── compute_diff tests ─────────────────────────────────────────────────────────

class TestComputeDiff:
    def test_new_file_not_in_tracker(self):
        """Rule 1 — path not previously tracked → New."""
        f = _file()
        result = compute_diff([f], tracker={})
        assert len(result) == 1
        assert result[0].action == SyncAction.NEW
        assert result[0].existing_drive_file_id == ""

    def test_unchanged_file(self):
        """Rule 4 — same path, same modified_at, same created_by → Unchanged."""
        f = _file()
        tracker = {f.nas_path: _tracker_row(f.nas_path)}
        result = compute_diff([f], tracker)
        assert result[0].action == SyncAction.UNCHANGED

    def test_updated_by_modified_at(self):
        """Rule 2 — same path, different modified_at → Updated."""
        f = _file(modified_at="2024-03-20T10:00:00Z")
        tracker = {
            f.nas_path: _tracker_row(f.nas_path, modified_at="2024-01-15T08:00:00Z")
        }
        result = compute_diff([f], tracker)
        assert result[0].action == SyncAction.UPDATED
        assert result[0].existing_drive_file_id == "drive-abc-123"
        assert result[0].existing_drive_link == "https://drive.google.com/file/abc"

    def test_updated_by_created_by(self):
        """Rule 3 — same path + modified_at but different created_by → Updated (edge case)."""
        f = _file(created_by="jsmith")  # different from tracker's "jsmith"
        tracker = {f.nas_path: _tracker_row(f.nas_path, created_by="jsmith")}
        result = compute_diff([f], tracker)
        assert result[0].action == SyncAction.UPDATED

    def test_unchanged_when_created_by_blank(self):
        """If either created_by is blank, rule 3 should not fire — avoid false positives."""
        f = _file(created_by="")
        tracker = {f.nas_path: _tracker_row(f.nas_path, created_by="jsmith")}
        result = compute_diff([f], tracker)
        # modified_at matches and created_by check is skipped (f.created_by blank)
        assert result[0].action == SyncAction.UNCHANGED

    def test_multiple_files_mixed_actions(self):
        """Different files can have different actions in the same diff."""
        new_file   = _file(name="new.pdf",       nas_path="\\\\nas\\share\\new.pdf")
        same_file  = _file(name="same.xlsx",     nas_path="\\\\nas\\share\\same.xlsx")
        upd_file   = _file(name="upd.docx",      nas_path="\\\\nas\\share\\upd.docx",
                           modified_at="2024-06-01T00:00:00Z")

        tracker = {
            same_file.nas_path: _tracker_row(same_file.nas_path),
            upd_file.nas_path:  _tracker_row(upd_file.nas_path,
                                             modified_at="2024-01-01T00:00:00Z"),
        }

        results = compute_diff([new_file, same_file, upd_file], tracker)
        actions = {r.file.nas_path: r.action for r in results}

        assert actions[new_file.nas_path]  == SyncAction.NEW
        assert actions[same_file.nas_path] == SyncAction.UNCHANGED
        assert actions[upd_file.nas_path]  == SyncAction.UPDATED


# ── find_deleted tests ─────────────────────────────────────────────────────────

class TestFindDeleted:
    def _tracker(self, paths: list[str]) -> dict:
        return {p: _tracker_row(p) for p in paths}

    def test_no_deletions_when_all_present(self):
        f = _file()
        tracker = {f.nas_path: _tracker_row(f.nas_path)}
        assert find_deleted([f], tracker) == []

    def test_detects_missing_file(self):
        """A tracker entry with no matching NAS file is returned as deleted."""
        still_present = _file(name="keep.pdf", nas_path="\\\\nas\\share\\keep.pdf")
        gone_path = "\\\\nas\\share\\gone.xlsx"
        tracker = {
            still_present.nas_path: _tracker_row(still_present.nas_path),
            gone_path: _tracker_row(gone_path),
        }
        deleted = find_deleted([still_present], tracker)
        assert len(deleted) == 1
        assert deleted[0]["NAS Path"] == gone_path

    def test_already_deleted_files_still_returned(self):
        """find_deleted returns all absent tracker rows regardless of their current Status.
        The caller (main.py) decides whether to emit a new Sync Log row."""
        gone_path = "\\\\nas\\share\\gone.xlsx"
        tracker = {gone_path: _tracker_row(gone_path, status=SyncAction.DELETED.value)}
        deleted = find_deleted([], tracker)
        assert len(deleted) == 1
        assert deleted[0]["Status"] == SyncAction.DELETED.value

    def test_empty_tracker(self):
        assert find_deleted([_file()], {}) == []

    def test_empty_nas_files_returns_all_tracker_rows(self):
        tracker = self._tracker(["\\\\nas\\share\\a.pdf", "\\\\nas\\share\\b.pdf"])
        deleted = find_deleted([], tracker)
        assert len(deleted) == 2
