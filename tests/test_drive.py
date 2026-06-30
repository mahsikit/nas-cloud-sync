"""
tests/test_drive.py — unit tests for drive._mime and drive._ensure_folder.

All tests are pure / offline — uses a hand-rolled fake Drive service.
"""

from __future__ import annotations

from unittest.mock import MagicMock, call

import pytest

from src.drive import _mime, _ensure_folder, _folder_id_cache


# ── helpers ────────────────────────────────────────────────────────────────────

def _fake_service(existing_folder_id: str | None = None) -> MagicMock:
    """
    Build a minimal fake Drive service.

    If `existing_folder_id` is set, the first files().list() call returns a
    folder with that ID (simulating an already-existing Drive folder).
    Otherwise list() returns an empty result, so the code will create a folder.
    """
    svc = MagicMock()

    if existing_folder_id:
        list_response = {"files": [{"id": existing_folder_id}]}
    else:
        list_response = {"files": []}

    create_response = {"id": "new-folder-id-xyz"}

    svc.files.return_value.list.return_value.execute.return_value = list_response
    svc.files.return_value.create.return_value.execute.return_value = create_response

    return svc


# ── _mime tests ────────────────────────────────────────────────────────────────

class TestMime:
    def test_xlsx(self):
        assert _mime("report.xlsx") == (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )

    def test_pdf(self):
        assert _mime("scan.pdf") == "application/pdf"

    def test_unknown_extension_returns_octet_stream(self):
        assert _mime("data.xyzunknown123") == "application/octet-stream"

    def test_no_extension(self):
        assert _mime("README") == "application/octet-stream"

    def test_docx(self):
        assert "wordprocessingml" in _mime("doc.docx")


# ── _ensure_folder tests ───────────────────────────────────────────────────────

class TestEnsureFolder:
    def setup_method(self):
        """Clear the module-level folder cache before each test."""
        _folder_id_cache.clear()

    def test_empty_subfolder_returns_parent_id(self):
        svc = _fake_service()
        result = _ensure_folder(svc, "drive-id", "root-folder-id", "")
        assert result == "root-folder-id"
        svc.files.assert_not_called()

    def test_single_level_existing_folder(self):
        """If the folder already exists on Drive, use its ID without creating."""
        svc = _fake_service(existing_folder_id="existing-id-001")
        result = _ensure_folder(svc, "drive-id", "root-folder-id", "2024")
        assert result == "existing-id-001"
        # create should not have been called
        svc.files.return_value.create.assert_not_called()

    def test_single_level_new_folder_created(self):
        """If the folder does not exist, create it and return the new ID."""
        svc = _fake_service(existing_folder_id=None)
        result = _ensure_folder(svc, "drive-id", "root-folder-id", "2024")
        assert result == "new-folder-id-xyz"
        svc.files.return_value.create.assert_called_once()

    def test_folder_id_cached_second_call_skips_api(self):
        """A second call with the same subfolder path must not hit the API again."""
        svc = _fake_service(existing_folder_id=None)
        _ensure_folder(svc, "drive-id", "root-folder-id", "2024")
        list_calls_after_first = svc.files.return_value.list.call_count

        # Second call — should be served from cache
        _ensure_folder(svc, "drive-id", "root-folder-id", "2024")
        assert svc.files.return_value.list.call_count == list_calls_after_first

    def test_forward_and_back_slashes_treated_as_same_path(self):
        """
        '2024/January' and '2024\\January' should resolve to the same cache key
        and the same Drive folder.
        """
        svc = _fake_service(existing_folder_id=None)
        id_forward = _ensure_folder(svc, "drive-id", "root-folder-id", "2024/January")
        _folder_id_cache.clear()
        svc2 = _fake_service(existing_folder_id=None)
        id_back = _ensure_folder(svc2, "drive-id", "root-folder-id", "2024\\January")
        # Both should create the same two-level path and return the innermost folder
        assert id_forward == id_back
