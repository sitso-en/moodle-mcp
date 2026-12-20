"""moodle-mcp: a personal, read-only MCP server for your own Moodle courses.

Tools: list courses, list course files, save a course file to Google Drive,
upcoming deadlines, assignments, grades. Nothing reads, answers or submits quizzes.

Run locally:  python server.py
"""

from __future__ import annotations

import asyncio
import hmac
import html
import logging
import os
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations

from config import load_config
from moodle import MoodleClient

cfg = load_config()
TZ = ZoneInfo(cfg.timezone)
moodle = MoodleClient(cfg.moodle_url, cfg.moodle_token)

drive = None
if cfg.drive_enabled:
    from drive import DriveUploader

    drive = DriveUploader(
        cfg.google_client_id, cfg.google_client_secret, cfg.google_refresh_token, cfg.drive_folder_id  # type: ignore[arg-type]
    )

mcp = MCPServer(
    "moodle",
    instructions=(
        "Read-only access to the user's own Moodle courses: courses, course files, deadlines, "
        "assignments and grades. Use list_course_files to get a file_url before "
        "save_file_to_drive. Dates are in the user's time zone."
    ),
)

# httpx logs every request URL at INFO, and Moodle file URLs carry the token. Keep it quiet.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


def _when(ts: int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), TZ).strftime("%a %d %b %Y, %H:%M %Z")


def _plain(text: str | None, limit: int = 600) -> str:
    """HTML from Moodle to short plain text."""
    if not text:
        return ""
    text = re.sub(r"<(br|/p|/li|/div)\s*/?>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


async def _course_names() -> dict[int, str]:
    courses = await moodle.call("core_enrol_get_users_courses", userid=await moodle.userid())
    return {int(c["id"]): c.get("fullname") or c.get("shortname", "") for c in courses}


@mcp.tool(annotations=READ_ONLY)
async def list_courses() -> list[dict[str, Any]]:
    """List the courses you're enrolled in (id, name, short code, last opened)."""
    courses = await moodle.call("core_enrol_get_users_courses", userid=await moodle.userid())
    return [
        {
            "id": c["id"],
            "name": c.get("fullname"),
            "short_name": c.get("shortname"),
            "last_opened": _when(c.get("lastaccess")),
            "progress_percent": c.get("progress"),
        }
        for c in courses
    ]


@mcp.tool(annotations=READ_ONLY)
async def list_course_files(course_id: int, name_contains: str | None = None) -> dict[str, Any]:
    """List the downloadable files in one course, grouped by section.

    Each file has a file_url to pass to save_file_to_drive. Use name_contains to filter by
    file or activity name (case-insensitive).
    """
    sections = await moodle.call("core_course_get_contents", courseid=course_id)
    needle = (name_contains or "").lower()
    out: list[dict[str, Any]] = []
    total = 0
    for section in sections:
        files = []
        for module in section.get("modules", []):
            for item in module.get("contents") or []:
                if item.get("type") != "file" or not item.get("fileurl"):
                    continue
                label = f"{module.get('name', '')} {item.get('filename', '')}".lower()
                if needle and needle not in label:
                    continue
                files.append(
                    {
                        "activity": module.get("name"),
                        "activity_type": module.get("modname"),
                        "file_name": item.get("filename"),
                        "folder_path": item.get("filepath") if item.get("filepath") not in (None, "/") else None,
                        "size_kb": round((item.get("filesize") or 0) / 1024, 1),
                        "mime_type": item.get("mimetype"),
                        "modified": _when(item.get("timemodified")),
                        "file_url": item["fileurl"],
                    }
                )
        if files:
            total += len(files)
            out.append({"section": section.get("name"), "files": files})
    return {"course_id": course_id, "file_count": total, "sections": out}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
async def save_file_to_drive(
    file_url: str,
    file_name: str | None = None,
    subfolder: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Download one course file from Moodle and save it to your Google Drive folder.

    file_url comes from list_course_files. subfolder (e.g. the course short name) is created
    inside your Drive folder if missing. A file with the same name is skipped unless overwrite=True.
    """
    if drive is None:
        raise ToolError(
            "Google Drive isn't set up on this server yet. Set GOOGLE_CLIENT_ID, "
            "GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN and DRIVE_FOLDER_ID, then redeploy."
        )
    path, content_type, size = await moodle.download(file_url)
    try:
        name = file_name or unquote(os.path.basename(urlparse(file_url).path)) or "moodle-file"
        result = await asyncio.to_thread(drive.upload, path, name, content_type, subfolder, overwrite)
    finally:
        os.unlink(path)
    return {**result, "size_kb": round(size / 1024, 1)}


@mcp.tool(annotations=READ_ONLY)
async def upcoming_deadlines(days_ahead: int = 14, limit: int = 50) -> list[dict[str, Any]]:
    """Deadlines and other dated to-dos from your Moodle timeline, soonest first.

    Shows only each item's name, course and date. days_ahead is capped at 120, limit at 50.
    """
    now = int(time.time())
    days_ahead = max(1, min(days_ahead, 120))
    res = await moodle.call(
        "core_calendar_get_action_events_by_timesort",
        timesortfrom=now - 86400,  # include anything that went overdue in the last day
        timesortto=now + days_ahead * 86400,
        limitnum=max(1, min(limit, 50)),
        limittononsuspendedevents=True,
    )
    return [
        {
            "name": e.get("activityname") or e.get("name"),
            "event": e.get("name"),
            "type": e.get("modulename"),
            "course": (e.get("course") or {}).get("fullname"),
            "due": _when(e.get("timesort")),
            "overdue": e.get("overdue", False),
            "link": e.get("url") or e.get("viewurl"),
        }
        for e in res.get("events", [])
    ]


@mcp.tool(annotations=READ_ONLY)
async def list_assignments(course_id: int | None = None, include_past: bool = False) -> list[dict[str, Any]]:
    """Assignments with their due and cut-off dates and a short brief.

    Pass course_id for one course, or leave it out for all your courses. Past-due ones are
    left out unless include_past=True.
    """
    course_ids = [course_id] if course_id else list((await _course_names()).keys())
    if not course_ids:
        return []
    res = await moodle.call("mod_assign_get_assignments", courseids=course_ids)
    now = int(time.time())
    out = []
    for course in res.get("courses", []):
        for a in course.get("assignments", []):
            due = a.get("duedate") or 0
            if not include_past and due and due < now:
                continue
            out.append(
                {
                    "course": course.get("fullname"),
                    "name": a.get("name"),
                    "due": _when(due),
                    "cut_off": _when(a.get("cutoffdate")),
                    "opens": _when(a.get("allowsubmissionsfromdate")),
                    "brief": _plain(a.get("intro")),
                    "_due_ts": due or 2**31,
                }
            )
    out.sort(key=lambda x: x.pop("_due_ts"))
    return out


@mcp.tool(annotations=READ_ONLY)
async def get_grades() -> list[dict[str, Any]]:
    """Your overall grade in each course, as Moodle's grade overview shows it."""
    names = await _course_names()
    res = await moodle.call("gradereport_overview_get_course_grades", userid=await moodle.userid())
    return [
        {
            "course": names.get(int(g["courseid"]), g["courseid"]),
            "grade": g.get("grade"),
            "raw_grade": g.get("rawgrade"),
            "rank": g.get("rank"),
        }
        for g in res.get("grades", [])
    ]


# --- HTTP app with a shared-secret gate -------------------------------------------------

class SecretGate:
    """Lets a request through only with the secret, sent either as
    `Authorization: Bearer <secret>` or as the first path segment: /<secret>/mcp.

    Unauthorized requests get 404, not 401: a 401 would make Claude start an OAuth sign-in
    that this server doesn't offer.
    """

    def __init__(self, app, secret: str) -> None:
        self.app = app
        self.secret = secret.encode()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path: str = scope["path"]
        if path == "/health":
            return await _plain_response(send, 200, b"ok")

        for key, value in scope.get("headers", []):
            if key == b"authorization" and value[:7].lower() == b"bearer ":
                if hmac.compare_digest(value[7:].strip(), self.secret):
                    return await self.app(scope, receive, send)

        first, _, rest = path.lstrip("/").partition("/")
        if hmac.compare_digest(first.encode(), self.secret):
            new_path = "/" + rest
            scope = {**scope, "path": new_path, "raw_path": new_path.encode()}
            return await self.app(scope, receive, send)

        return await _plain_response(send, 404, b"not found")


async def _plain_response(send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def build_app():
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=cfg.allowed_hosts,
        # The shared secret already blocks other callers; Origin checking is off so a connector
        # that sends an unexpected Origin header isn't turned away.
        validate_origin=False,
    )
    inner = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=security,
        host=cfg.host,
    )
    return SecretGate(inner, cfg.auth_token)


app = build_app()

if __name__ == "__main__":
    print(f"moodle-mcp on http://{cfg.host}:{cfg.port}  (Drive {'on' if drive else 'off'})")
    # access_log=False: the request path can contain the secret, so never log it.
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info", access_log=False, proxy_headers=True)
