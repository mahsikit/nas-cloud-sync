"""
main.py — NAS → Google Drive incremental sync orchestrator.

Flow:
  1. Preflight  — verify NAS share is reachable
  2. State load — read File Tracker tab (last-known state)
  3. NAS scan   — walk share, collect NASFile metadata
  4. Diff       — classify each file: New / Updated / Unchanged
  5. DSM owners — fetch owner info from Synology ONLY for New/Updated files
  6. Upload     — for New/Updated: read bytes, enrich metadata, upload to Drive
                  (checkpointed every CHECKPOINT_EVERY files to preserve _drive_file_id)
  7. Deletions  — detect NAS-deleted files; mark Deleted in tracker, log once
  8. Report     — write back File Tracker + append remaining Sync Log rows
  9. Notify     — send one summary email per run (top-10 by size + totals)

Run with --dry-run to print the plan without writing anything.
"""

from __future__ import annotations

import itertools
import logging
import os
import sys
from pathlib import PurePath

from .config import parse_args
from .diff import DiffResult, SyncAction, compute_diff, find_deleted, is_upload_candidate
from .nas import NASFile, connect, download_to_temp, preflight, walk
from .metadata import enrich, OOXML_EXTENSIONS
from .synology import SynologyClient
from .notify import FileSummaryRow, send_run_summary
from .sheets import (
    append_sync_log,
    build_client,
    fmt_dt,
    load_tracker,
    now_iso,
    write_tracker,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
    handlers=[logging.StreamHandler(sys.stdout)],
)
# Suppress low-level SMB protocol chatter — only show warnings and above
logging.getLogger("smbprotocol").setLevel(logging.WARNING)
log = logging.getLogger(__name__)


def _build_tracker_rows(
    nas_files: list[NASFile],
    snapshot: dict[str, dict],
    deleted_snapshot: dict[str, dict],
) -> list[dict]:
    """
    Build the ordered list of rows to write to the File Tracker tab.

    Active files (present on NAS) are listed first, in walk order.
    Deleted files (in deleted_snapshot) are appended after, so the sheet
    retains the audit trail without clobbering active rows.
    Row numbers (No) are assigned sequentially across the full combined list.
    """
    rows: list[dict] = []
    row_num = 1

    for f in nas_files:
        snap = snapshot.get(f.nas_path, {})
        rows.append({
            "No": row_num,
            "Subfolder": snap.get("Subfolder", f.subfolder),
            "File Name": snap.get("File Name", f.name),
            "NAS Path": f.nas_path,
            "Google Drive Link": snap.get("Google Drive Link", ""),
            "Created By": snap.get("Created By", ""),
            "Created At": snap.get("Created At", fmt_dt(f.created_at)),
            "Last Modified By": snap.get("Last Modified By", ""),
            "Last Modified At": snap.get("Last Modified At", fmt_dt(f.modified_at)),
            "Last Synced At": snap.get("Last Synced At", ""),
            "Status": snap.get("Status", ""),
            "File Size": snap.get("File Size", str(f.size_bytes)),
            "_drive_file_id": snap.get("_drive_file_id", ""),
        })
        row_num += 1

    # Append Deleted rows so they survive in the sheet (Drive copy is kept)
    for nas_path, snap in deleted_snapshot.items():
        rows.append({
            "No": row_num,
            "Subfolder": snap.get("Subfolder", ""),
            "File Name": snap.get("File Name", ""),
            "NAS Path": nas_path,
            "Google Drive Link": snap.get("Google Drive Link", ""),
            "Created By": snap.get("Created By", ""),
            "Created At": snap.get("Created At", ""),
            "Last Modified By": snap.get("Last Modified By", ""),
            "Last Modified At": snap.get("Last Modified At", ""),
            "Last Synced At": snap.get("Last Synced At", ""),
            "Status": snap.get("Status", SyncAction.DELETED.value),
            "File Size": snap.get("File Size", ""),
            "_drive_file_id": snap.get("_drive_file_id", ""),
        })
        row_num += 1

    return rows


def main() -> None:
    cfg = parse_args()
    run_ts = now_iso()
    log.info("=== NAS→Drive sync started | dry_run=%s | run=%s ===", cfg.dry_run, run_ts)

    # ── 1. NAS session + preflight ────────────────────────────────────────────
    connect(cfg.nas_host, cfg.nas_share, cfg.nas_user, cfg.nas_pass)
    try:
        preflight(cfg.nas_host, cfg.nas_share, cfg.nas_folder)
    except RuntimeError as exc:
        log.critical("Preflight failed: %s", exc)
        sys.exit(1)

    # ── 2. Load last-known state from File Tracker ────────────────────────────
    if not cfg.dry_run:
        sheets_client = build_client(cfg.sa_json_path)
        spreadsheet = sheets_client.open_by_key(cfg.spreadsheet_id)
        tracker = load_tracker(spreadsheet)
    else:
        tracker = {}
        log.info("[dry-run] Skipping Sheet state load — treating all files as unknown")

    # ── 3. NAS scan + Synology owner lookup ───────────────────────────────────
    log.info("Scanning NAS share...")
    _walker = walk(cfg.nas_host, cfg.nas_share, cfg.nas_folder)
    if cfg.max_files is not None:
        nas_files = []
        upload_candidates = 0
        for _f in _walker:
            nas_files.append(_f)
            if is_upload_candidate(_f, tracker):
                upload_candidates += 1
            if upload_candidates >= cfg.max_files:
                break
        log.info(
            "Walked %d NAS files to find %d upload candidates (--max-files=%d)",
            len(nas_files), upload_candidates, cfg.max_files,
        )
    else:
        nas_files = list(_walker)
        log.info("Found %d files on NAS", len(nas_files))

    def _dsm_path(f: NASFile) -> str:
        """Build the DSM path for a file, matching what FileStation returns."""
        parts = [cfg.nas_share]
        if cfg.nas_folder:
            parts.append(cfg.nas_folder)
        if f.subfolder:
            parts.extend(f.subfolder.replace(chr(92), "/").split("/"))
        parts.append(f.name)
        return "/" + "/".join(p for p in parts if p)

    # ── 4. Diff ───────────────────────────────────────────────────────────────
    diffs: list[DiffResult] = compute_diff(nas_files, tracker)

    new_count       = sum(1 for d in diffs if d.action == SyncAction.NEW)
    updated_count   = sum(1 for d in diffs if d.action == SyncAction.UPDATED)
    unchanged_count = sum(1 for d in diffs if d.action == SyncAction.UNCHANGED)
    log.info("Diff: New=%d  Updated=%d  Unchanged=%d", new_count, updated_count, unchanged_count)

    if cfg.dry_run:
        _print_dry_run(diffs)
        log.info("[dry-run] Done — no files uploaded, no sheets written.")
        return

    # ── 5. Synology DSM owner lookup — only for New/Updated files ─────────────
    # Queries only the files we're about to upload rather than recursing the
    # entire share, keeping DSM load proportional to actual changes (not total
    # file count). Unchanged files already have their owner saved in the tracker.
    syno_owners: dict[str, str] = {}
    files_to_upload = [d.file for d in diffs if d.action in (SyncAction.NEW, SyncAction.UPDATED)]
    if files_to_upload:
        syno = SynologyClient(cfg.nas_host, cfg.nas_dsm_port, cfg.nas_user, cfg.nas_pass)
        try:
            syno.login()
            dsm_paths = [_dsm_path(f) for f in files_to_upload]
            syno_owners = syno.get_owners(dsm_paths)
            syno.logout()
            log.info("DSM owner info fetched for %d/%d files (New+Updated only)",
                     len(syno_owners), len(files_to_upload))
        except Exception as exc:
            log.warning("Synology DSM owner lookup failed (will use blank): %s", exc)

    def _get_owner(f: NASFile) -> str:
        return syno_owners.get(_dsm_path(f), "")

    # ── 7. Upload ─────────────────────────────────────────────────────────────
    from . import drive as drv
    drive_svc = drv.build_service(cfg.sa_json_path)

    snapshot: dict[str, dict] = {k: dict(v) for k, v in tracker.items()}
    # deleted_snapshot accumulates rows for files no longer on NAS — populated in step 6
    deleted_snapshot: dict[str, dict] = {}

    sync_log_rows: list[dict] = []     # rows accumulated since the last checkpoint flush
    email_rows: list[FileSummaryRow] = []

    uploads_since_checkpoint = 0       # count of New/Updated files processed since last flush

    for diff in diffs:
        f = diff.file

        if diff.action == SyncAction.UNCHANGED:
            if f.nas_path in snapshot:
                snapshot[f.nas_path]["Status"] = "Unchanged"
            email_rows.append(FileSummaryRow(
                name=f.name, subfolder=f.subfolder, action="Unchanged",
                size_bytes=f.size_bytes, drive_link=snapshot.get(f.nas_path, {}).get("Google Drive Link", ""),
            ))
            continue

        error_reason  = ""
        drive_file_id = diff.existing_drive_file_id
        drive_link    = diff.existing_drive_link
        tmp_path: str | None = None

        try:
            # Stream NAS file to a temp file on disk — never loads the whole
            # file into RAM, so GB-scale videos won't trigger an OOM kill.
            tmp_path = download_to_temp(f.nas_path)

            # OOXML metadata extraction: read bytes only for small Office files.
            # All other types (images, PDFs, videos) skip the RAM read entirely.
            ext = PurePath(f.name).suffix.lower()
            file_bytes: bytes | None = None
            if ext in OOXML_EXTENSIONS:
                with open(tmp_path, "rb") as _fh:
                    file_bytes = _fh.read()

            enrich(f, file_bytes, synology_owner=_get_owner(f))

            if diff.action == SyncAction.NEW:
                drive_file_id, drive_link = drv.upload_new(
                    drive_svc,
                    cfg.shared_drive_id,
                    cfg.destination_folder_id,
                    f.subfolder,
                    f.name,
                    tmp_path,
                )
            else:  # UPDATED
                if drive_file_id:
                    drive_file_id, drive_link = drv.upload_update(
                        drive_svc, drive_file_id, f.name, tmp_path
                    )
                else:
                    log.warning("No Drive file ID for Updated '%s'; uploading as new.", f.nas_path)
                    drive_file_id, drive_link = drv.upload_new(
                        drive_svc,
                        cfg.shared_drive_id,
                        cfg.destination_folder_id,
                        f.subfolder,
                        f.name,
                        tmp_path,
                    )

            snapshot[f.nas_path] = {
                "Subfolder": f.subfolder,
                "File Name": f.name,
                "NAS Path": f.nas_path,
                "Google Drive Link": drive_link,
                "Created By": f.created_by,
                "Created At": fmt_dt(f.created_at),
                "Last Modified By": f.modified_by,
                "Last Modified At": fmt_dt(f.modified_at),
                "Last Synced At": now_iso(),
                "Status": diff.action.value,
                "File Size": str(f.size_bytes),
                "_drive_file_id": drive_file_id,
            }

            email_rows.append(FileSummaryRow(
                name=f.name, subfolder=f.subfolder, action=diff.action.value,
                size_bytes=f.size_bytes, drive_link=drive_link,
            ))
            sync_log_rows.append({
                "Timestamp Run": run_ts,
                "File Name": f.name,
                "Subfolder": f.subfolder,
                "Action": diff.action.value,
                "Changed By": f.modified_by or f.created_by,
                "Changed At": fmt_dt(f.modified_at),
                "Google Drive Link": drive_link,
                "Email Notified?": "No",
                "Error Reason": "",
            })
            uploads_since_checkpoint += 1

        except Exception as exc:
            error_reason = str(exc)
            log.error("FAILED '%s': %s", f.nas_path, error_reason)

            email_rows.append(FileSummaryRow(
                name=f.name, subfolder=f.subfolder, action="Failed",
                size_bytes=f.size_bytes, drive_link=drive_link, error_reason=error_reason,
            ))
            sync_log_rows.append({
                "Timestamp Run": run_ts,
                "File Name": f.name,
                "Subfolder": f.subfolder,
                "Action": "Failed",
                "Changed By": f.modified_by or f.created_by,
                "Changed At": fmt_dt(f.modified_at),
                "Google Drive Link": drive_link,
                "Email Notified?": "Yes",  # covered by run summary email
                "Error Reason": error_reason,
            })
            uploads_since_checkpoint += 1

        finally:
            # Always remove the temp file — both on success and on error.
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        # ── Checkpoint: flush File Tracker every CHECKPOINT_EVERY uploads ──────
        if uploads_since_checkpoint >= cfg.checkpoint_every:
            log.info(
                "Checkpoint: flushing tracker after %d uploads...",
                uploads_since_checkpoint,
            )
            write_tracker(spreadsheet, _build_tracker_rows(nas_files, snapshot, deleted_snapshot))
            if sync_log_rows:
                append_sync_log(spreadsheet, sync_log_rows)
                sync_log_rows = []
            uploads_since_checkpoint = 0

    # ── 8. Deletion handling ──────────────────────────────────────────────────
    # Skip deletion detection when --max-files is set: the NAS walk is
    # intentionally partial, so files not reached are not necessarily deleted.
    if cfg.max_files is not None:
        log.info("Skipping deletion detection (--max-files=%d, partial walk)", cfg.max_files)
        deleted_rows = []
    else:
        deleted_rows = find_deleted(nas_files, tracker)
    deleted_count = 0

    for prev_row in deleted_rows:
        nas_path = prev_row.get("NAS Path", "")
        prev_status = prev_row.get("Status", "")

        # Mark as Deleted in snapshot (keeps Drive link + _drive_file_id intact)
        deleted_snapshot[nas_path] = dict(prev_row)
        deleted_snapshot[nas_path]["Status"] = SyncAction.DELETED.value

        # Only log the first time a file goes missing (avoid repeated Deleted rows)
        if prev_status != SyncAction.DELETED.value:
            sync_log_rows.append({
                "Timestamp Run": run_ts,
                "File Name": prev_row.get("File Name", ""),
                "Subfolder": prev_row.get("Subfolder", ""),
                "Action": SyncAction.DELETED.value,
                "Changed By": prev_row.get("Last Modified By", "") or prev_row.get("Created By", ""),
                "Changed At": prev_row.get("Last Modified At", ""),
                "Google Drive Link": prev_row.get("Google Drive Link", ""),
                "Email Notified?": "No",
                "Error Reason": "",
            })
            deleted_count += 1
            log.info("Marked as Deleted (no longer on NAS): %s", nas_path)

    if deleted_count:
        log.info("Deletions detected: %d new, %d already-deleted", deleted_count,
                 len(deleted_rows) - deleted_count)

    # ── 9. Write back sheets ──────────────────────────────────────────────────
    write_tracker(spreadsheet, _build_tracker_rows(nas_files, snapshot, deleted_snapshot))
    append_sync_log(spreadsheet, sync_log_rows)

    # ── 10. Send one summary email for the whole run ─────────────────────────
    failed_count = sum(1 for r in email_rows if r.action == "Failed")

    # Email disabled — re-enable once SMTP/sender credentials are decided
    # send_run_summary(
    #     smtp_user=cfg.smtp_user,
    #     smtp_app_password=cfg.smtp_app_password,
    #     recipients=cfg.alert_recipients,
    #     run_timestamp=run_ts,
    #     all_files=email_rows,
    # )

    log.info(
        "=== Sync complete: New=%d  Updated=%d  Unchanged=%d  Deleted=%d  Failed=%d ===",
        new_count, updated_count, unchanged_count, deleted_count, failed_count,
    )

    if failed_count > 0:
        sys.exit(1)


def _print_dry_run(diffs: list[DiffResult]) -> None:
    print("\n─── DRY RUN PLAN ──────────────────────────────────")
    for d in diffs:
        print(f"  [{d.action.value:10s}]  {d.file.nas_path}")
    print("────────────────────────────────────────────────────\n")


if __name__ == "__main__":
    main()
