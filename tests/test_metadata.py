"""
tests/test_metadata.py — unit tests for metadata._read_ooxml_core and metadata.enrich.

All tests are pure / offline — builds tiny in-memory OOXML zips without touching disk.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone

import pytest

from src.metadata import _read_ooxml_core, enrich
from src.nas import NASFile


# ── helpers ────────────────────────────────────────────────────────────────────

def _make_ooxml(creator: str = "", modified_by: str = "") -> bytes:
    """Build the minimal bytes of a .xlsx-style zip with docProps/core.xml."""
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties '
        '  xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
        '  xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'  <dc:creator>{creator}</dc:creator>'
        f'  <cp:lastModifiedBy>{modified_by}</cp:lastModifiedBy>'
        '</cp:coreProperties>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("docProps/core.xml", core_xml)
    return buf.getvalue()


def _nas_file(name: str = "report.xlsx") -> NASFile:
    return NASFile(
        name=name,
        subfolder="2024/Jan",
        nas_path=f"\\\\nas\\share\\2024\\Jan\\{name}",
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        modified_at=datetime(2024, 1, 15, tzinfo=timezone.utc),
        size_bytes=2048,
    )


# ── _read_ooxml_core tests ─────────────────────────────────────────────────────

class TestReadOoxmlCore:
    def test_parses_creator_and_modified_by(self):
        b = _make_ooxml(creator="jsmith", modified_by="jsmith")
        creator, modified_by = _read_ooxml_core(b)
        assert creator == "jsmith"
        assert modified_by == "jsmith"

    def test_empty_fields_return_empty_strings(self):
        b = _make_ooxml(creator="", modified_by="")
        creator, modified_by = _read_ooxml_core(b)
        assert creator == ""
        assert modified_by == ""

    def test_garbage_bytes_returns_empty_strings(self):
        """Corrupt or non-zip input must not raise — returns empty strings."""
        creator, modified_by = _read_ooxml_core(b"not a zip file")
        assert creator == ""
        assert modified_by == ""

    def test_zip_without_core_xml(self):
        """A valid zip that has no docProps/core.xml returns empty strings."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/workbook.xml", "<workbook/>")
        creator, modified_by = _read_ooxml_core(buf.getvalue())
        assert creator == ""
        assert modified_by == ""


# ── enrich tests ───────────────────────────────────────────────────────────────

class TestEnrich:
    def test_synology_owner_used_for_created_by(self):
        f = _nas_file("report.xlsx")
        enrich(f, file_bytes=None, synology_owner="jsmith")
        assert f.created_by == "jsmith"

    def test_office_file_uses_ooxml_modified_by(self):
        """For .xlsx files, enrich should prefer the OOXML lastModifiedBy for modified_by."""
        f = _nas_file("report.xlsx")
        b = _make_ooxml(creator="ooxml_creator", modified_by="ooxml_editor")
        enrich(f, file_bytes=b, synology_owner="syno_owner")
        # created_by prefers synology_owner
        assert f.created_by == "syno_owner"
        # modified_by comes from OOXML
        assert f.modified_by == "ooxml_editor"

    def test_office_file_falls_back_to_owner_when_ooxml_modified_by_blank(self):
        f = _nas_file("report.xlsx")
        b = _make_ooxml(creator="ooxml_creator", modified_by="")
        enrich(f, file_bytes=b, synology_owner="syno_owner")
        assert f.modified_by == "syno_owner"

    def test_non_office_file_uses_owner_for_modified_by(self):
        """For a PDF, modified_by falls back to the synology owner."""
        f = _nas_file("scan.pdf")
        enrich(f, file_bytes=b"irrelevant", synology_owner="jsmith")
        assert f.created_by == "jsmith"
        assert f.modified_by == "jsmith"

    def test_no_synology_owner_uses_ooxml_creator_for_created_by(self):
        """If synology_owner is blank, OOXML dc:creator fills created_by."""
        f = _nas_file("report.xlsx")
        b = _make_ooxml(creator="ooxml_creator", modified_by="ooxml_editor")
        enrich(f, file_bytes=b, synology_owner="")
        assert f.created_by == "ooxml_creator"

    def test_all_blank_stays_blank(self):
        """No owner, no file bytes, non-Office file — both fields stay blank."""
        f = _nas_file("scan.pdf")
        enrich(f, file_bytes=None, synology_owner="")
        assert f.created_by == ""
        assert f.modified_by == ""
