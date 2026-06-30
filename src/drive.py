"""
drive.py — Google Shared Drive upload with folder mirroring.

Folder structure on Drive mirrors the NAS subfolder hierarchy 1:1.
- New files    → files().create()  (returns ID + webViewLink)
- Updated files → files().update() with the existing file ID (overwrite
                  in-place; the Drive link never changes)

All API calls include supportsAllDrives=True so they work on Shared Drives.
"""

from __future__ import annotations

import logging
import mimetypes
from typing import Dict, Optional

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

log = logging.getLogger(__name__)

_SCOPES = ["https://www.googleapis.com/auth/drive"]

# Retry count for transient Drive API errors (429, 500-504).
# google-api-python-client applies randomised exponential backoff automatically.
_NUM_RETRIES = 5

# Chunk size for resumable uploads: 5 MB.  Data is read from disk in this
# sized pieces so RAM usage is capped regardless of file size.
_UPLOAD_CHUNK = 5 * 1024 * 1024

# Cache: subfolder path (relative) → Drive folder ID
_folder_id_cache: Dict[str, str] = {}


def build_service(sa_json_path: str):
    """Return an authenticated Drive API service object."""
    creds = service_account.Credentials.from_service_account_file(
        sa_json_path, scopes=_SCOPES
    )
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _mime(filename: str) -> str:
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _ensure_folder(
    service,
    shared_drive_id: str | None,
    parent_folder_id: str,
    subfolder: str,
) -> str:
    """
    Ensure the full subfolder path exists under parent_folder_id within the
    Shared Drive.  Creates intermediate folders as needed.
    Returns the Drive folder ID for the deepest folder.
    """
    if not subfolder:
        return parent_folder_id

    # Split on both forward- and back-slashes
    parts = [p for p in subfolder.replace("\\", "/").split("/") if p]
    current_parent = parent_folder_id
    accumulated = ""

    for part in parts:
        accumulated = f"{accumulated}/{part}".lstrip("/")

        if accumulated in _folder_id_cache:
            current_parent = _folder_id_cache[accumulated]
            continue

        # Search for an existing folder with this name under current_parent
        q = (
            f"name = '{part}' "
            f"and '{current_parent}' in parents "
            f"and mimeType = 'application/vnd.google-apps.folder' "
            f"and trashed = false"
        )
        list_kwargs = dict(
            q=q,
            fields="files(id)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        if shared_drive_id:
            list_kwargs["driveId"] = shared_drive_id
            list_kwargs["corpora"] = "drive"
        resp = service.files().list(**list_kwargs).execute(num_retries=_NUM_RETRIES)
        files = resp.get("files", [])

        if files:
            folder_id = files[0]["id"]
        else:
            # Create the folder
            meta = {
                "name": part,
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [current_parent],
            }
            created = (
                service.files()
                .create(
                    body=meta,
                    fields="id",
                    supportsAllDrives=True,
                )
                .execute(num_retries=_NUM_RETRIES)
            )
            folder_id = created["id"]
            log.info("Created Drive folder '%s' (id=%s)", accumulated, folder_id)

        _folder_id_cache[accumulated] = folder_id
        current_parent = folder_id

    return current_parent


def upload_new(
    service,
    shared_drive_id: str,
    destination_folder_id: str,
    subfolder: str,
    filename: str,
    tmp_path: str,
) -> tuple[str, str]:
    """
    Upload a new file from a local temp file path.

    Uses MediaFileUpload with chunked resumable upload so only _UPLOAD_CHUNK
    bytes are held in RAM at once — safe for GB-scale files.
    Returns (drive_file_id, web_view_link).
    """
    parent_id = _ensure_folder(service, shared_drive_id, destination_folder_id, subfolder)
    media = MediaFileUpload(tmp_path, mimetype=_mime(filename), resumable=True, chunksize=_UPLOAD_CHUNK)
    meta = {"name": filename, "parents": [parent_id]}

    result = (
        service.files()
        .create(
            body=meta,
            media_body=media,
            fields="id,webViewLink",
            supportsAllDrives=True,
        )
        .execute(num_retries=_NUM_RETRIES)
    )
    log.info("Uploaded new file '%s' → %s", filename, result.get("webViewLink"))
    return result["id"], result.get("webViewLink", "")


def upload_update(
    service,
    file_id: str,
    filename: str,
    tmp_path: str,
) -> tuple[str, str]:
    """
    Overwrite an existing Drive file in-place (same ID, same link).

    Uses MediaFileUpload with chunked resumable upload so only _UPLOAD_CHUNK
    bytes are held in RAM at once — safe for GB-scale files.
    Returns (drive_file_id, web_view_link).
    """
    media = MediaFileUpload(tmp_path, mimetype=_mime(filename), resumable=True, chunksize=_UPLOAD_CHUNK)

    result = (
        service.files()
        .update(
            fileId=file_id,
            media_body=media,
            fields="id,webViewLink",
            supportsAllDrives=True,
        )
        .execute(num_retries=_NUM_RETRIES)
    )
    log.info("Overwrote existing file '%s' (id=%s)", filename, file_id)
    return result["id"], result.get("webViewLink", "")
