"""
tests/test_nas.py — unit tests for nas._to_utc and nas._unc.

All tests are pure / offline — no SMB connections.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta

import pytest

from src.nas import _to_utc, _unc


class TestToUtc:
    def test_float_unix_timestamp(self):
        """A float Unix timestamp is converted to UTC-aware datetime."""
        result = _to_utc(0.0)
        assert result == datetime(1970, 1, 1, tzinfo=timezone.utc)
        assert result.tzinfo is not None

    def test_int_unix_timestamp(self):
        result = _to_utc(1_700_000_000)
        assert result.tzinfo == timezone.utc

    def test_naive_datetime_assumed_utc(self):
        """A naive (no tzinfo) datetime is treated as UTC."""
        naive = datetime(2024, 6, 1, 12, 0, 0)
        result = _to_utc(naive)
        assert result.tzinfo == timezone.utc
        assert result.year == 2024

    def test_aware_datetime_converted_to_utc(self):
        """An aware datetime with a non-UTC timezone is converted to UTC."""
        wib = timezone(timedelta(hours=7))  # Asia/Jakarta
        local_dt = datetime(2024, 6, 1, 19, 0, 0, tzinfo=wib)  # 19:00 WIB = 12:00 UTC
        result = _to_utc(local_dt)
        assert result.tzinfo == timezone.utc
        assert result.hour == 12

    def test_already_utc_datetime_unchanged(self):
        utc_dt = datetime(2024, 3, 15, 9, 30, 0, tzinfo=timezone.utc)
        result = _to_utc(utc_dt)
        assert result == utc_dt


class TestUnc:
    def test_simple_path(self):
        assert _unc("nas.example.local", "Docs") == "\\\\nas.example.local\\Docs"

    def test_path_with_single_part(self):
        result = _unc("host", "share", "folder")
        assert result == "\\\\host\\share\\folder"

    def test_path_with_multiple_parts(self):
        result = _unc("host", "share", "parent", "child", "file.xlsx")
        assert result == "\\\\host\\share\\parent\\child\\file.xlsx"

    def test_forward_slashes_normalised_to_backslash(self):
        """Parts passed with forward slashes should be normalised."""
        result = _unc("host", "share", "sub/folder")
        assert result == "\\\\host\\share\\sub\\folder"

    def test_no_extra_parts(self):
        result = _unc("h", "s")
        assert result == "\\\\h\\s"
