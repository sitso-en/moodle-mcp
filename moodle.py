"""Thin async client for Moodle's REST web service (the API the Moodle mobile app uses).

Read-only by design: only the functions in READ_ONLY_FUNCTIONS can be called.
"""

from __future__ import annotations

import os
import tempfile
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from mcp.server.mcpserver.exceptions import ToolError

# Every function the server is allowed to call. All are in Moodle's official mobile
# service (moodle_mobile_app) and none of them change anything on the site.
READ_ONLY_FUNCTIONS = frozenset(
    {
        "core_webservice_get_site_info",
        "core_enrol_get_users_courses",
        "core_course_get_contents",
        "core_calendar_get_action_events_by_timesort",
        "mod_assign_get_assignments",
        "gradereport_overview_get_course_grades",
    }
)

MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024  # 200 MB; Railway's free plan has little RAM and disk


class MoodleError(ToolError):
    """Shown to Claude as the tool's error message."""


def _flatten(params: dict[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Encode nested params the way Moodle's REST server expects: courseids[0]=5, options[0][name]=x."""
    out: list[tuple[str, str]] = []
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if value is None:
            continue
        if isinstance(value, dict):
            out += _flatten(value, name)
        elif isinstance(value, (list, tuple)):
            out += _flatten({str(i): v for i, v in enumerate(value)}, name)
        elif isinstance(value, bool):
            out.append((name, "1" if value else "0"))
        else:
            out.append((name, str(value)))
    return out


class MoodleClient:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        base = urlparse(self.base_url)
        self._scheme, self._host = base.scheme, base.netloc.lower()
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=False)
        self._userid: int | None = None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(self, function: str, **params: Any) -> Any:
        if function not in READ_ONLY_FUNCTIONS:
            raise MoodleError(f"{function} is not on this server's read-only list")
        data = [("wstoken", self._token), ("wsfunction", function), ("moodlewsrestformat", "json")]
        data += _flatten(params)
        resp = await self._http.post(
            f"{self.base_url}/webservice/rest/server.php",
            content=urlencode(data).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if resp.status_code != 200:
            raise MoodleError(f"Moodle answered HTTP {resp.status_code} for {function}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise MoodleError(f"Moodle did not return JSON for {function}; check MOODLE_URL") from exc
        if isinstance(body, dict) and "exception" in body:
            # e.g. invalidtoken, accessexception (function not allowed on this site's service)
            raise MoodleError(f"{function}: {body.get('errorcode')}: {body.get('message')}")
        return body

    async def userid(self) -> int:
        if self._userid is None:
            info = await self.call("core_webservice_get_site_info")
            self._userid = int(info["userid"])
        return self._userid

    def check_file_url(self, file_url: str) -> str:
        """Allow only file links on our own Moodle host, and return the URL with the token added."""
        parsed = urlparse(file_url)
        if parsed.scheme != self._scheme or parsed.netloc.lower() != self._host:
            raise MoodleError("file_url must be a link on your own Moodle site (from list_course_files)")
        if "/pluginfile.php/" not in parsed.path:
            raise MoodleError("file_url must be a pluginfile.php link (from list_course_files)")
        query = [(k, v) for k, v in parse_qsl(parsed.query) if k != "token"]
        # Web service file links need the token as a query parameter.
        query.append(("token", self._token))
        return urlunparse(parsed._replace(query=urlencode(query)))

    async def download(self, file_url: str) -> tuple[str, str, int]:
        """Stream a course file to a temp file. Returns (path, content_type, size)."""
        url = self.check_file_url(file_url)
        tmp = tempfile.NamedTemporaryFile(prefix="moodle-", delete=False)
        size = 0
        try:
            async with self._http.stream("GET", url) as resp:
                if resp.status_code != 200:
                    raise MoodleError(f"Moodle answered HTTP {resp.status_code} for the file")
                content_type = resp.headers.get("content-type", "application/octet-stream").split(";")[0]
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise MoodleError("file is over the 200 MB limit")
                    tmp.write(chunk)
            tmp.close()
            if content_type == "application/json":
                # Moodle reports a bad token or missing file as a small JSON error, not a file.
                with open(tmp.name, encoding="utf-8", errors="replace") as fh:
                    text = fh.read(2000)
                if '"errorcode"' in text or '"exception"' in text:
                    raise MoodleError(f"Moodle refused the download: {text[:300]}")
            return tmp.name, content_type, size
        except BaseException:
            tmp.close()
            os.unlink(tmp.name)
            raise
