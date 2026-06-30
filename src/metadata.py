"""
metadata.py — resolve Created By / Last Modified By from NAS metadata.

Strategy (hybrid):
  Created By   = for Office files: dc:creator from docProps/core.xml (reliable).
                 Otherwise: SMB Owner SID → AD username (best-effort on Linux;
                 will be blank if SID is unresolvable without winbind/Windows).
  Modified By  = for Office files: cp:lastModifiedBy from docProps/core.xml.
                 Falls back to Created By value for all other file types.
"""

from __future__ import annotations

import io
import logging
import zipfile
import xml.etree.ElementTree as ET
from pathlib import PurePath

log = logging.getLogger(__name__)

OOXML_EXTENSIONS = {".xlsx", ".docx", ".pptx", ".xlsm", ".pptm", ".dotx", ".potx"}
_OOXML_EXTENSIONS = OOXML_EXTENSIONS  # backward-compat alias

_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DC_NS = "http://purl.org/dc/elements/1.1/"


def resolve_owner_name(owner_sid: str) -> str:
    """Attempt SID → AD username. Best-effort — returns blank on Linux without winbind."""
    if not owner_sid:
        return ""

    try:
        import win32security  # type: ignore[import]
        sid_obj = win32security.GetBinarySid(owner_sid)
        name, domain, _ = win32security.LookupAccountSid(None, sid_obj)
        return f"{domain}\\{name}" if domain else name
    except Exception:
        pass

    try:
        import subprocess
        result = subprocess.run(
            ["wbinfo", "--sid-to-name", owner_sid],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass

    return ""  # blank is cleaner than a raw SID in the Sheet


def _read_ooxml_core(file_bytes: bytes) -> tuple[str, str]:
    """
    Read docProps/core.xml from an OOXML zip and return (creator, lastModifiedBy).
    Both default to empty string if not found.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
            if "docProps/core.xml" not in zf.namelist():
                return "", ""
            root = ET.fromstring(zf.read("docProps/core.xml"))

            creator = ""
            modified_by = ""

            for child in root.iter():
                tag = child.tag
                if (tag == f"{{{_DC_NS}}}creator" or tag == "creator") and child.text:
                    creator = child.text.strip()
                if (tag.endswith("}lastModifiedBy") or tag == "lastModifiedBy") and child.text:
                    modified_by = child.text.strip()

            return creator, modified_by
    except Exception as exc:
        log.debug("Could not read OOXML core.xml: %s", exc)
        return "", ""


def enrich(nas_file, file_bytes: bytes | None = None, synology_owner: str = "") -> None:
    """
    Mutate a NASFile in-place: populate created_by and modified_by.

    synology_owner: owner username from Synology DSM API (preferred over SID resolution).
    For Office files, internal OOXML metadata takes priority for Modified By.
    """
    ext = PurePath(nas_file.name).suffix.lower()

    # Created By: Synology API owner is most reliable across all file types
    owner = synology_owner or resolve_owner_name(nas_file.owner_sid)
    nas_file.created_by = owner

    # Modified By: for Office files use internal lastModifiedBy; else use owner
    if file_bytes is not None and ext in _OOXML_EXTENSIONS:
        ooxml_creator, modified_by = _read_ooxml_core(file_bytes)
        # Prefer OOXML creator for Created By if Synology didn't give us one
        if not nas_file.created_by and ooxml_creator:
            nas_file.created_by = ooxml_creator
        nas_file.modified_by = modified_by if modified_by else owner
    else:
        nas_file.modified_by = owner
