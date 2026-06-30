"""
config.py — load environment/secrets and expose a single Config object.

All secrets are injected via environment variables (locally via .env,
in GitHub Actions via repo Secrets).  Nothing is hardcoded here.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile

from dotenv import load_dotenv

load_dotenv()


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise EnvironmentError(f"Required environment variable '{name}' is not set.")
    return value


class Config:
    # ── NAS ──────────────────────────────────────────────────────────────────
    nas_host: str
    nas_share: str
    nas_folder: str
    nas_user: str
    nas_pass: str
    nas_dsm_port: int          # Synology DSM web port (default 5000)

    # ── Google Drive ─────────────────────────────────────────────────────────
    sa_json_path: str          # path to a temp file containing the SA JSON
    shared_drive_id: str
    destination_folder_id: str

    # ── Google Sheets ────────────────────────────────────────────────────────
    spreadsheet_id: str

    # ── Email ────────────────────────────────────────────────────────────────
    smtp_user: str
    smtp_app_password: str
    alert_recipients: list[str]

    # ── Runtime ──────────────────────────────────────────────────────────────
    dry_run: bool
    max_files: int | None       # if set, truncate NAS scan to this many files (testing only)
    checkpoint_every: int       # flush File Tracker to Sheets after this many uploads
    _tmp_sa_file: tempfile.NamedTemporaryFile | None = None  # keep reference to prevent cleanup

    def __init__(self, dry_run: bool = False) -> None:
        self.nas_host = _require("NAS_HOST")
        self.nas_share = _require("NAS_SHARE")
        self.nas_folder = os.getenv("NAS_FOLDER", "")  # empty = sync share root
        self.nas_user = _require("NAS_USER")
        self.nas_pass = _require("NAS_PASS")
        self.nas_dsm_port = int(os.getenv("NAS_DSM_PORT", "5000"))

        self.shared_drive_id = _require("GDRIVE_SHARED_DRIVE_ID")
        self.destination_folder_id = _require("GDRIVE_DESTINATION_FOLDER_ID")
        self.spreadsheet_id = _require("GSHEETS_SPREADSHEET_ID")

        self.smtp_user = os.getenv("SMTP_USER", "")
        self.smtp_app_password = os.getenv("SMTP_APP_PASSWORD", "")
        recipients_raw = os.getenv("ALERT_RECIPIENTS", "")
        self.alert_recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]

        self.dry_run = dry_run or os.getenv("DRY_RUN", "false").lower() in ("1", "true", "yes")
        self.max_files = None
        self.checkpoint_every = int(os.getenv("CHECKPOINT_EVERY", "100"))

        # SA JSON: prefer inline JSON string (GitHub Secret), fall back to a file path
        sa_json_str = os.getenv("GDRIVE_SA_JSON", "")
        sa_json_path = os.getenv("GDRIVE_SA_JSON_PATH", "")

        if sa_json_str:
            # Write inline JSON to a temp file so google-auth can read it the normal way
            self._tmp_sa_file = tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", delete=False
            )
            self._tmp_sa_file.write(sa_json_str)
            self._tmp_sa_file.flush()
            self.sa_json_path = self._tmp_sa_file.name
        elif sa_json_path:
            if not os.path.isfile(sa_json_path):
                raise FileNotFoundError(f"SA JSON file not found: {sa_json_path}")
            self.sa_json_path = sa_json_path
        else:
            raise EnvironmentError(
                "Either GDRIVE_SA_JSON (inline JSON) or GDRIVE_SA_JSON_PATH must be set."
            )

    def cleanup(self) -> None:
        """Remove the temp SA JSON file if we created one."""
        if self._tmp_sa_file:
            try:
                os.unlink(self._tmp_sa_file.name)
            except OSError:
                pass


def parse_args() -> Config:
    parser = argparse.ArgumentParser(description="NAS → Google Drive incremental sync")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scan and diff without uploading or writing to Sheets",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        metavar="N",
        help="Limit NAS scan to the first N files (for testing)",
    )
    args = parser.parse_args()
    cfg = Config(dry_run=args.dry_run)
    cfg.max_files = args.max_files
    return cfg
