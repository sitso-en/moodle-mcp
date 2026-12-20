"""One-time, run on your own machine: sign in to Google and print the values the server needs.

It opens a browser for Google sign-in (sign in with the account whose Drive should get the
files), then prints GOOGLE_REFRESH_TOKEN and DRIVE_FOLDER_ID.

    python mint_google_token.py --folder-name "Moodle files"
    python mint_google_token.py --folder-id <id>   # try an existing folder first

Needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env (a "Desktop app" OAuth client).
"""

from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from drive import FOLDER_MIME, SCOPES, TOKEN_URI


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder-name", default="Moodle files", help="name of the Drive folder to create")
    parser.add_argument("--folder-id", help="existing folder id to try first")
    parser.add_argument("--login-hint", help="Google account email to preselect on the sign-in page")
    args = parser.parse_args()

    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        sys.exit("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env first.")

    flow = InstalledAppFlow.from_client_config(
        {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": TOKEN_URI,
                "redirect_uris": ["http://localhost"],
            }
        },
        scopes=SCOPES,
    )
    extra = {"login_hint": args.login_hint} if args.login_hint else {}
    # prompt=consent + offline access makes Google return a refresh token every time.
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent", **extra)
    if not creds.refresh_token:
        sys.exit("Google returned no refresh token. Remove the app at myaccount.google.com/permissions and retry.")

    svc = build("drive", "v3", credentials=creds, cache_discovery=False)
    folder_id = None
    if args.folder_id:
        try:
            f = svc.files().get(fileId=args.folder_id, fields="id, name, mimeType, capabilities/canAddChildren").execute()
            if f["mimeType"] == FOLDER_MIME and f.get("capabilities", {}).get("canAddChildren"):
                folder_id = f["id"]
                print(f"Using existing folder '{f['name']}'.")
        except HttpError as exc:
            print(f"This app can't use folder {args.folder_id} (HTTP {exc.resp.status}); "
                  "drive.file only reaches folders the app made. Creating a new one.")
    if folder_id is None:
        f = svc.files().create(body={"name": args.folder_name, "mimeType": FOLDER_MIME}, fields="id, webViewLink").execute()
        folder_id = f["id"]
        print(f"Created Drive folder '{args.folder_name}': {f['webViewLink']}")

    print("\nAdd these to .env and to Railway's Variables (keep them secret):\n")
    print(f"GOOGLE_REFRESH_TOKEN={creds.refresh_token}")
    print(f"DRIVE_FOLDER_ID={folder_id}")


if __name__ == "__main__":
    main()
