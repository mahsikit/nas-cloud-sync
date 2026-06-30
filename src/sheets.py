"""
sheets.py — Google Sheets state store + audit log.

Tab 1: File Tracker  (current-state snapshot, one row per file, upserted in-place)
Tab 2: Sync Log      (append-only audit trail of every action per run)

The File Tracker tab doubles as the persisted state between runs.
We read it at startup, use it as the diff baseline, and write back after processing.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import gspread
from google.oauth2 import service_account

log = logging.getLogger(__name__)

# ── Column definitions ──────────────────────────────────────────────────────

FILE_TRACKER_HEADERS = [
    "No",
    "Subfolder",
    "File Name",
    "NAS Path",
    "Google Drive Link",
    "Created By",
    "Created At",
    "Last Modified By",
    "Last Modified At",
    "Last Synced At",
    "Status",
    "File Size",
    "_drive_file_id",   # internal column — hidden in the sheet but used for updates
]

SYNC_LOG_HEADERS = [
    "Timestamp Run",
    "File Name",
    "Subfolder",
    "Action",
    "Changed By",
    "Changed At",
    "Google Drive Link",
    "Email Notified?",
    "Error Reason",
]

_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def build_client(sa_json_path: str) -> gspread.Client:
    creds = service_account.Credentials.from_service_account_file(
        sa_json_path, scopes=_SCOPES
    )
    return gspread.authorize(creds)


def _ensure_tab(spreadsheet: gspread.Spreadsheet, title: str, headers: list[str]) -> gspread.Worksheet:
    """Return the worksheet, creating it (with header row) if it doesn't exist."""
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=len(headers))
        log.info("Created tab '%s'", title)

    # Ensure the header row is correct
    existing_headers = ws.row_values(1)
    if existing_headers != headers:
        ws.update("A1", [headers])
        log.info("Wrote headers to tab '%s'", title)

    return ws


def load_tracker(spreadsheet: gspread.Spreadsheet) -> Dict[str, Dict[str, str]]:
    """
    Read the File Tracker tab and return a dict keyed by NAS Path.
    Each value is a dict of column-name → cell value.
    """
    ws = _ensure_tab(spreadsheet, "File Tracker", FILE_TRACKER_HEADERS)
    records = ws.get_all_records(expected_headers=FILE_TRACKER_HEADERS, default_blank="")
    state: Dict[str, Dict[str, str]] = {}
    for row in records:
        nas_path = row.get("NAS Path", "")
        if nas_path:
            state[nas_path] = {k: str(v) for k, v in row.items()}
    log.info("Loaded %d records from File Tracker", len(state))
    return state


def write_tracker(
    spreadsheet: gspread.Spreadsheet,
    rows: list[dict],
) -> None:
    """
    Overwrite the File Tracker tab data rows (rows 2-N) with the current snapshot.
    Preserves the header row written by _ensure_tab.
    """
    ws = _ensure_tab(spreadsheet, "File Tracker", FILE_TRACKER_HEADERS)

    data = []
    for i, row in enumerate(rows, start=1):
        data.append([row.get(col, "") for col in FILE_TRACKER_HEADERS])

    needed_rows = max(len(data) + 1, 10)  # +1 for header row
    if ws.row_count < needed_rows:
        ws.resize(rows=needed_rows)

    if not data:
        # Nothing to write — clear rows below the header if any exist
        if ws.row_count > 1:
            ws.delete_rows(2, ws.row_count)
        return

    # Overwrite data starting at A2
    ws.update("A2", data, value_input_option="USER_ENTERED")

    # Remove any stale rows beyond our current data
    last_data_row = 1 + len(data)
    if ws.row_count > last_data_row:
        ws.delete_rows(last_data_row + 1, ws.row_count)

    log.info("Wrote %d rows to File Tracker", len(data))


def append_sync_log(
    spreadsheet: gspread.Spreadsheet,
    log_rows: list[dict],
) -> None:
    """Append rows to the Sync Log tab (audit trail)."""
    if not log_rows:
        return
    ws = _ensure_tab(spreadsheet, "Sync Log", SYNC_LOG_HEADERS)
    data = [[row.get(col, "") for col in SYNC_LOG_HEADERS] for row in log_rows]
    ws.append_rows(data, value_input_option="USER_ENTERED", insert_data_option="INSERT_ROWS")
    log.info("Appended %d rows to Sync Log", len(data))


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_dt(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
