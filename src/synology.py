"""
synology.py — Synology DSM FileStation API client.

Used to fetch real file owner (Created By) for all file types,
since SMB on Linux cannot resolve NTFS owner SIDs without winbind.

API used: SYNO.FileStation.List v2 with additional=["owner","time"]
"""

from __future__ import annotations

import logging
import urllib.parse
import urllib.request
import json
from typing import Optional

log = logging.getLogger(__name__)

_TIMEOUT = 15


class SynologyClient:
    def __init__(self, host: str, port: int, username: str, password: str) -> None:
        self._base = f"http://{host}:{port}/webapi/entry.cgi"
        self._sid: Optional[str] = None
        self._username = username
        self._password = password

    def login(self) -> None:
        params = {
            "api": "SYNO.API.Auth",
            "version": "7",
            "method": "login",
            "account": self._username,
            "passwd": self._password,
            "session": "FileStation",
            "format": "sid",
        }
        resp = self._post(params)
        if not resp.get("success"):
            raise RuntimeError(f"Synology DSM login failed: {resp}")
        self._sid = resp["data"]["sid"]
        log.info("Synology DSM session started for user '%s'", self._username)

    def logout(self) -> None:
        if self._sid:
            try:
                self._post({"api": "SYNO.API.Auth", "version": "7", "method": "logout", "session": "FileStation"})
            except Exception:
                pass
            self._sid = None

    def get_owners(self, dsm_paths: list[str], batch_size: int = 50) -> dict[str, str]:
        """
        Return a dict of DSM path → owner username for the given file paths.

        Uses SYNO.FileStation.GetInfo which accepts a targeted list of paths,
        so the NAS only needs to look up the files we actually care about
        (typically just the New/Updated files for the current run) rather than
        recursing through the entire share.

        Paths are sent in batches of `batch_size` to stay within URL limits.
        """
        result: dict[str, str] = {}
        for i in range(0, len(dsm_paths), batch_size):
            batch = dsm_paths[i : i + batch_size]
            params = {
                "api": "SYNO.FileStation.List",
                "version": "2",
                "method": "getinfo",
                "path": json.dumps(batch),
                "additional": '["owner"]',
            }
            resp = self._post(params)
            if not resp.get("success"):
                log.warning("FileStation GetInfo failed (batch %d): %s", i // batch_size, resp)
                continue
            for f in resp["data"].get("files", []):
                owner = f.get("additional", {}).get("owner", {}).get("user", "")
                result[f["path"]] = owner
        return result

    def list_folder(self, folder_path: str) -> dict[str, dict]:
        """
        Recursively list all files under folder_path.
        Retained for debugging/one-off use. The main sync pipeline uses
        get_owners() instead to avoid scanning the entire share.
        """
        result: dict[str, dict] = {}
        self._recurse(folder_path, result)
        return result

    def _recurse(self, folder_path: str, result: dict[str, dict]) -> None:
        offset = 0
        limit = 1000
        while True:
            params = {
                "api": "SYNO.FileStation.List",
                "version": "2",
                "method": "list",
                "folder_path": folder_path,
                "additional": '["owner","time"]',
                "limit": str(limit),
                "offset": str(offset),
            }
            resp = self._post(params)
            if not resp.get("success"):
                log.warning("FileStation list failed for '%s': %s", folder_path, resp)
                return

            files = resp["data"].get("files", [])
            for f in files:
                name = f["name"]
                if name in (".DS_Store", "Thumbs.db", "desktop.ini", "._.DS_Store"):
                    continue
                additional = f.get("additional", {})
                owner = additional.get("owner", {}).get("user", "")
                time_info = additional.get("time", {})
                if f["isdir"]:
                    self._recurse(f["path"], result)
                else:
                    result[f["path"]] = {
                        "owner": owner,
                        "crtime": time_info.get("crtime", 0),
                        "mtime": time_info.get("mtime", 0),
                    }

            total = resp["data"].get("total", 0)
            offset += len(files)
            if offset >= total:
                break

    def _post(self, params: dict) -> dict:
        if self._sid and "method" in params and params.get("method") != "login":
            params["_sid"] = self._sid
        data = urllib.parse.urlencode(params).encode()
        req = urllib.request.Request(self._base, data=data)
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return json.loads(resp.read())
