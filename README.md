# nas-gdrive-sync

Incremental sync of the `your-NAS-share` NAS share (79,856 files, 237 GB) to Google Drive, with a Google Sheets monitoring report.

## How it works

1. Connects to the NAS share over SMB (via `smbprotocol` — no OS mount needed).
2. Reads the **File Tracker** tab of the Master Sync Report spreadsheet as the persisted state.
3. Walks the NAS share recursively and classifies each file as **New / Updated / Unchanged / Deleted**.
4. Fetches file owner from Synology DSM API — only for New/Updated files, keeping NAS load proportional to actual changes.
5. Uploads new/changed files to the destination **Shared Drive** folder, mirroring the subfolder structure.
   - _New_ files are created; _Updated_ files are overwritten in-place (same Drive link, no duplicates).
   - File Tracker is checkpointed every 25 uploads so a crash never loses progress.
6. Files deleted from NAS are **kept on Drive** (archive) — their tracker row is marked `Status=Deleted`.
7. Writes the updated snapshot back to **File Tracker** and appends audit rows to **Sync Log**.

## Prerequisites

### 1. Google service account

1. Create a service account in Google Cloud console.
2. Enable the **Google Drive API** and **Google Sheets API** for the project.
3. Download the service account JSON key.
4. Create (or designate) a **Shared Drive**; add the service account as a **Content manager**.
5. Inside that Shared Drive, create the destination folder and note its ID (from the URL).
6. Create the **"Master Sync Report"** spreadsheet inside the Shared Drive and share it with the SA email (`Editor`). Note its spreadsheet ID (from the URL).

### 2. Gmail App Password (optional — for email alerts)

1. Enable 2-Step Verification on the sender Gmail account.
2. Generate an App Password at <https://myaccount.google.com/apppasswords>.

### 3. Gitea repo secrets

Go to **Repository → Settings → Secrets** and add:

| Secret name | Value |
|---|---|
| `NAS_HOST` | `nas.example.local` |
| `NAS_SHARE` | `your-NAS-share` |
| `NAS_FOLDER` | _(leave empty — syncs from share root)_ |
| `NAS_USER` | Windows/AD username with read access |
| `NAS_PASS` | Password |
| `GDRIVE_SA_JSON` | Full contents of the service-account JSON file |
| `GDRIVE_SHARED_DRIVE_ID` | Shared Drive ID from the URL |
| `GDRIVE_DESTINATION_FOLDER_ID` | Destination folder ID from the URL |
| `GSHEETS_SPREADSHEET_ID` | Spreadsheet ID from the URL |
| `SMTP_USER` | _(optional)_ Gmail address for sending alerts |
| `SMTP_APP_PASSWORD` | _(optional)_ 16-char Gmail app password |
| `ALERT_RECIPIENTS` | _(optional)_ Comma-separated email addresses for failure alerts |

## Running locally

```bash
# 1. Clone and install
pip install -r requirements.txt

# 2. Copy and fill in the env file
cp .env.example .env
# edit .env — set all variables

# 3. Dry run (no uploads, no sheets writes) — all files
python -m src.main --dry-run

# 4. Dry run limited to first 100 files (fast check)
python -m src.main --dry-run --max-files 100

# 5. Real run limited to first 100 files (test before full sync)
python -m src.main --max-files 100

# 6. Full real run
python -m src.main
```

`--max-files N` walks the NAS until N **New or Updated** files are found — Unchanged files don't count toward the limit, so re-running after a sync will skip already-uploaded files and keep looking for new ones.

## Running tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

All tests run offline — no NAS, Drive, or Sheets connections needed.

## GitHub Actions

Trigger manually: **Repository → Actions → NAS → Google Drive Sync → Run workflow**

Two inputs are available in the trigger UI:

| Input | Default | Description |
|---|---|---|
| **Limit sync to first N files** | _(empty)_ | Leave empty for full sync. Enter e.g. `100` to test |
| **Dry run** | ☐ unchecked | Check to scan + diff only, no uploads or sheet writes |

**Recommended test sequence:**
1. Check **Dry run**, set files to `100` — confirms NAS connection is working
2. Uncheck **Dry run**, set files to `100` — confirms real uploads + Sheet rows
3. Uncheck **Dry run**, leave files empty — full overnight run (237 GB, ~15–25 hours)

**Scheduled**: runs automatically every **Friday at 23:00 WIB** (16:00 UTC). Can also be triggered manually anytime.

## Google Sheets — Master Sync Report

| Tab | Purpose |
|---|---|
| **File Tracker** | Current-state snapshot — one row per file, updated in-place each run |
| **Sync Log** | Append-only audit trail — every action from every run |

> The `_drive_file_id` column in File Tracker is internal (used for in-place overwrites).
> You can hide it in Google Sheets but **do not delete it** — losing this column causes re-uploads to create duplicates.

## Metadata

- **Created By**: NAS file owner, resolved via Synology DSM FileStation API (reliable across all file types).
- **Last Modified By**: For Office files (`.xlsx .docx .pptx` etc.), read from the file's internal `docProps/core.xml`. Falls back to file owner for other types.
- **Change detection** is keyed on `Modified At` timestamp — not file content.
- System directories (`#recycle`, `@eaDir`, `.@__thumb`) and OS metadata files (`.DS_Store`, `Thumbs.db`) are automatically skipped.
