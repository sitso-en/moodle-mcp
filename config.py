"""Environment config. Fails fast, naming every missing variable."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from urllib.parse import urlparse

from dotenv import load_dotenv

# Local dev: read .env if present. On Railway the variables come from the dashboard.
load_dotenv()

REQUIRED = ("MOODLE_URL", "MOODLE_TOKEN", "MCP_AUTH_TOKEN")
# Drive is all-or-nothing: set all four, or none (the server then runs without the download tool).
DRIVE_VARS = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN", "DRIVE_FOLDER_ID")


@dataclass(frozen=True)
class Config:
    moodle_url: str
    moodle_token: str
    auth_token: str
    timezone: str
    host: str
    port: int
    allowed_hosts: list[str]
    google_client_id: str | None
    google_client_secret: str | None
    google_refresh_token: str | None
    drive_folder_id: str | None

    @property
    def drive_enabled(self) -> bool:
        return self.drive_folder_id is not None


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def load_config() -> Config:
    errors: list[str] = []

    missing = [name for name in REQUIRED if _env(name) is None]
    if missing:
        errors.append("missing required variables: " + ", ".join(missing))

    drive_set = [name for name in DRIVE_VARS if _env(name) is not None]
    if drive_set and len(drive_set) != len(DRIVE_VARS):
        missing_drive = [name for name in DRIVE_VARS if name not in drive_set]
        errors.append(
            "Google Drive is half configured. Set all of "
            + ", ".join(DRIVE_VARS)
            + " or none of them. Missing: "
            + ", ".join(missing_drive)
        )

    moodle_url = (_env("MOODLE_URL") or "").rstrip("/")
    if moodle_url:
        parsed = urlparse(moodle_url)
        local = parsed.hostname in ("localhost", "127.0.0.1")  # plain http only for local testing
        if not parsed.netloc or not (parsed.scheme == "https" or (local and parsed.scheme == "http")):
            errors.append("MOODLE_URL must be the https:// address of your Moodle site, e.g. https://moodle.example.edu")

    auth_token = _env("MCP_AUTH_TOKEN") or ""
    if auth_token and (len(auth_token) < 32 or not auth_token.replace("-", "").replace("_", "").isalnum()):
        errors.append(
            "MCP_AUTH_TOKEN must be at least 32 characters of letters, digits, - or _ "
            "(generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\")"
        )

    port_raw = _env("PORT") or "8000"
    if not port_raw.isdigit():
        errors.append(f"PORT must be a number, got {port_raw!r}")

    if errors:
        print("moodle-mcp: config error, not starting:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        print("See .env.example for every variable.", file=sys.stderr)
        sys.exit(1)

    on_railway = _env("RAILWAY_ENVIRONMENT") is not None
    host = _env("HOST") or ("0.0.0.0" if on_railway else "127.0.0.1")

    allowed_hosts = ["localhost:*", "127.0.0.1:*", "[::1]:*"]
    if public := _env("RAILWAY_PUBLIC_DOMAIN"):
        allowed_hosts += [public, f"{public}:*"]
    for extra in (_env("EXTRA_ALLOWED_HOSTS") or "").split(","):
        if extra.strip():
            allowed_hosts.append(extra.strip())

    return Config(
        moodle_url=moodle_url,
        moodle_token=_env("MOODLE_TOKEN") or "",
        auth_token=auth_token,
        timezone=_env("TIMEZONE") or "Africa/Accra",
        host=host,
        port=int(port_raw),
        allowed_hosts=allowed_hosts,
        google_client_id=_env("GOOGLE_CLIENT_ID"),
        google_client_secret=_env("GOOGLE_CLIENT_SECRET"),
        google_refresh_token=_env("GOOGLE_REFRESH_TOKEN"),
        drive_folder_id=_env("DRIVE_FOLDER_ID"),
    )
