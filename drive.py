"""Google Drive uploads using the server's own OAuth client and a long-lived refresh token.

Scope is drive.file: the app can only see and write files and folders it created itself
(or that you picked for it). It cannot read the rest of your Drive.
"""

from __future__ import annotations

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from mcp.server.mcpserver.exceptions import ToolError

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
TOKEN_URI = "https://oauth2.googleapis.com/token"
FOLDER_MIME = "application/vnd.google-apps.folder"


class DriveError(ToolError):
    """Shown to Claude as the tool's error message."""


def _q(value: str) -> str:
    """Escape a value for a Drive search query string."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


class DriveUploader:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str, root_folder_id: str) -> None:
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=TOKEN_URI,
            client_id=client_id,
            client_secret=client_secret,
            scopes=SCOPES,
        )
        self._svc = build("drive", "v3", credentials=creds, cache_discovery=False)
        self.root_folder_id = root_folder_id

    def _find(self, name: str, parent_id: str, folder: bool) -> dict | None:
        mime = f"mimeType = '{FOLDER_MIME}'" if folder else f"mimeType != '{FOLDER_MIME}'"
        q = f"name = '{_q(name)}' and '{_q(parent_id)}' in parents and trashed = false and {mime}"
        res = self._svc.files().list(q=q, fields="files(id, name, webViewLink)", pageSize=1).execute()
        files = res.get("files", [])
        return files[0] if files else None

    def ensure_subfolder(self, name: str) -> str:
        existing = self._find(name, self.root_folder_id, folder=True)
        if existing:
            return existing["id"]
        meta = {"name": name, "mimeType": FOLDER_MIME, "parents": [self.root_folder_id]}
        return self._svc.files().create(body=meta, fields="id").execute()["id"]

    def upload(
        self, local_path: str, name: str, mime_type: str, subfolder: str | None, overwrite: bool
    ) -> dict:
        """Blocking. Call it from a worker thread."""
        try:
            parent = self.ensure_subfolder(subfolder) if subfolder else self.root_folder_id
            existing = self._find(name, parent, folder=False)
            if existing and not overwrite:
                return {"status": "already_in_drive", **existing}
            media = MediaFileUpload(local_path, mimetype=mime_type, resumable=True)
            if existing:
                f = self._svc.files().update(
                    fileId=existing["id"], media_body=media, fields="id, name, webViewLink"
                ).execute()
                return {"status": "replaced", **f}
            meta = {"name": name, "parents": [parent]}
            f = self._svc.files().create(body=meta, media_body=media, fields="id, name, webViewLink").execute()
            return {"status": "uploaded", **f}
        except HttpError as exc:
            if exc.resp.status == 404:
                raise DriveError(
                    "Drive can't see DRIVE_FOLDER_ID. With the drive.file scope the app can only write "
                    "into a folder it created; run mint_google_token.py to make one."
                ) from exc
            raise DriveError(f"Drive API error {exc.resp.status}: {exc.reason}") from exc
