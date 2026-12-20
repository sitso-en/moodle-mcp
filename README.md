# moodle-mcp

A personal, read-only MCP server that lets Claude read **your own** Moodle courses through Moodle's
official web service API (the one the Moodle mobile app uses), and save course files to Google Drive.

| Tool | Moodle function | What it does |
|---|---|---|
| `list_courses` | `core_enrol_get_users_courses` | Courses you're enrolled in |
| `list_course_files` | `core_course_get_contents` | Downloadable files in a course, by section, with a `file_url` each |
| `save_file_to_drive` | file download (`webservice/pluginfile.php`) | Downloads one file and uploads it to your Drive folder (optional subfolder, skips duplicates) |
| `upcoming_deadlines` | `core_calendar_get_action_events_by_timesort` | Your timeline: name, course and due date of each item |
| `list_assignments` | `mod_assign_get_assignments` | Assignments with due, cut-off and open dates and a short brief |
| `get_grades` | `gradereport_overview_get_course_grades` | Your overall grade per course |

All six Moodle functions are in Moodle's official mobile service (`moodle_mobile_app`), and none of
them change anything. `moodle.py` refuses any function that isn't on that list.

**Out of scope, on purpose:** nothing here reads, answers or submits quizzes or any other assessment.
Requests go out as your own account with httpx's normal user agent; your Moodle admins can see them in
their logs like any app's. Check your institution's IT rules before you run it.

## How it's put together

```
server.py              MCP server (official MCP Python SDK v2, streamable HTTP) + secret gate
moodle.py              Async Moodle REST client, read-only allowlist, token-safe file downloads
drive.py               Drive uploads with your own OAuth client (drive.file scope)
config.py              Env var loading; exits at startup naming anything missing
mint_google_token.py   One-time, on your machine: get a Google refresh token + Drive folder id
smoke_test.py          Calls the server the way Claude does
```

Secrets live only in environment variables (`.env` locally, Railway Variables in production).
`.env` is gitignored.

**The secret gate.** Every request needs `MCP_AUTH_TOKEN`, either as the first path segment
(`https://<host>/<MCP_AUTH_TOKEN>/mcp`) or as `Authorization: Bearer <MCP_AUTH_TOKEN>`. The path form
exists because Claude's custom connector form only offers request headers to some organizations
(beta); everyone can paste a URL. Anything without the secret gets a 404. The server turns off
access logs and httpx request logs so neither secret is written to your logs. Railway's own HTTP
logs may still show request paths, so treat your Railway project as private.

## What runs before you have every key

`config.py` checks variables at startup:

- `MOODLE_URL`, `MOODLE_TOKEN`, `MCP_AUTH_TOKEN` are required. If any is missing, the server prints
  which ones and exits with code 1, locally and on Railway.
- The four Google variables are all-or-nothing. With none set, the server runs and
  `save_file_to_drive` answers "Drive isn't set up yet". With some but not all set, it exits and
  names the missing ones.

So you can run the Moodle tools first and add Drive later.

---

## Setup

Python 3.11+ (Railway uses `.python-version`, set to 3.12).

### 0. Clone and install

```bash
git clone https://github.com/sitso-en/moodle-mcp.git
cd moodle-mcp
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste as MCP_AUTH_TOKEN in .env
```

Set `MOODLE_URL` in `.env` to your Moodle site's address, for example `https://moodle.example.edu`
(no trailing slash).

### 1. Get your Moodle token

**Option A, no password typed anywhere (try this first).** In Moodle on the web, open your profile
menu > **Preferences** > **Security keys**. If you've signed in to the Moodle mobile app, there's a
key for **Moodle mobile web service**. Copy it into `MOODLE_TOKEN`. (Some sites hide this page.)

**Option B, the token endpoint.** This is what the mobile app does with a username and password:

```bash
curl -s "$MOODLE_URL/login/token.php" \
  --data-urlencode "username=YOUR_USERNAME" \
  --data-urlencode "password=YOUR_PASSWORD" \
  --data "service=moodle_mobile_app"
# {"token":"...","privatetoken":"..."}   -> put "token" in MOODLE_TOKEN
```

Run it in your own terminal, then clear it from your shell history. If your site signs you in through
a university/Microsoft page instead of a Moodle password, Option B won't work; use Option A.

Check the token:

```bash
curl -s "$MOODLE_URL/webservice/rest/server.php" \
  -d "wstoken=$MOODLE_TOKEN" -d "wsfunction=core_webservice_get_site_info" -d "moodlewsrestformat=json" \
  | python -m json.tool | head -20
```

You should see your name and `userid`. An `invalidtoken` error means the token is wrong or expired.

### 2. Run it locally (Moodle tools only)

```bash
python server.py                                    # http://127.0.0.1:8000
python smoke_test.py                                # lists the 6 tools
python smoke_test.py --call list_courses
python smoke_test.py --call upcoming_deadlines --args '{"days_ahead": 30}'
python smoke_test.py --call list_course_files --args '{"course_id": 123}'
```

An `accessexception` on one tool means your site's mobile service doesn't allow that function; the
other tools still work.

### 3. Google Drive (optional, one time)

The server uploads with **your own** Google OAuth client, so you create one. About 10 minutes.

1. Go to https://console.cloud.google.com, sign in with the Google account whose Drive should get
   the files, and create a project (any name).
2. **APIs & Services > Library**: enable **Google Drive API**.
3. **Google Auth Platform** (or **OAuth consent screen**): choose **External**, fill in app name and
   your email. Under **Data access** add the scope `.../auth/drive.file`. Under **Audience**, add your
   own Gmail as a test user.
4. **Publish the app** (Audience > Publish app, status **In production**). This matters: while an app
   is in **Testing**, Google expires its refresh tokens 7 days after you sign in, and the server
   would stop uploading after a week. `drive.file` is a non-sensitive scope, so publishing a
   personal app like this one shouldn't need Google's verification.
5. **Clients > Create client > Desktop app**. Copy the client ID and secret into `.env` as
   `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
6. Mint the refresh token:

   ```bash
   python mint_google_token.py --folder-name "Moodle files"
   # optional: --login-hint you@gmail.com   (preselects the account)
   # optional: --folder-id <id>             (try an existing folder first, see below)
   ```

   A browser opens; sign in with the same Google account and allow access. The script prints
   `GOOGLE_REFRESH_TOKEN=...` and `DRIVE_FOLDER_ID=...`. Put both in `.env`.

**Why the script makes its own folder.** `drive.file` only lets the app see files and folders it
created (or that you picked for it). A folder you made yourself in Drive is invisible to it, so
uploads into it would fail. `--folder-id` tries yours first and falls back to creating a new one,
and tells you which happened. You can rename or move the app's folder in Drive freely afterwards.

Restart `python server.py`; it should print `Drive on`. Then:

```bash
python smoke_test.py --call save_file_to_drive \
  --args '{"file_url": "<a file_url from list_course_files>", "subfolder": "MATH 101"}'
```

### 4. Deploy to Railway

1. Push this repo to GitHub (keep `.env` out; it's gitignored).
2. In Railway: **New Project > Deploy from GitHub repo >** `moodle-mcp`. Railway builds it with
   `requirements.txt`; `railway.json` sets the start command (`python server.py`) and the health check
   (`/health`).
3. Service **Variables**: add `MOODLE_URL`, `MOODLE_TOKEN`, `MCP_AUTH_TOKEN`, and (when ready) the four
   Google variables. Don't set `PORT` or `HOST`; Railway provides `PORT` and the server binds `0.0.0.0`
   when it sees `RAILWAY_ENVIRONMENT`.
4. **Settings > Networking > Generate Domain.** The server accepts that domain automatically through
   `RAILWAY_PUBLIC_DOMAIN`. For a custom domain, add it to `EXTRA_ALLOWED_HOSTS`.
5. Check it:

   ```bash
   curl https://<your-app>.up.railway.app/health          # ok
   python smoke_test.py --url https://<your-app>.up.railway.app --call list_courses
   ```

If a deploy crashes at once, open **Deploy Logs**: a missing variable is named there.

### 5. Connect it to Claude

In Claude: **Settings > Connectors** (in some apps, **Connections**) > **Add custom connector**.

- **Name:** Moodle
- **URL:** `https://<your-app>.up.railway.app/<MCP_AUTH_TOKEN>/mcp`
- Leave the OAuth client ID and secret empty.

If your form shows **Request headers**, you can instead use the URL
`https://<your-app>.up.railway.app/mcp` with header `Authorization: Bearer <MCP_AUTH_TOKEN>`.

Then ask Claude things like "what's due this week on Moodle?" or "save the week 3 slides from
Calculus to Drive".

## Rotating secrets

- **MCP_AUTH_TOKEN:** generate a new one, update Railway, then update the connector URL in Claude.
- **MOODLE_TOKEN:** Security keys page > reset, or get a new one with step 1.
- **Google:** remove the app at https://myaccount.google.com/permissions, then rerun
  `mint_google_token.py`.

## Not verified

- Whether your Moodle site limits which functions the mobile service allows, or sets an expiry on
  tokens. Both are site settings; the tools report Moodle's error if so.
- How the server behaves against a real Moodle and real Drive account: it was tested against a mock
  Moodle and a stubbed Drive uploader.

## License

MIT
