# Its2Pawan Downloader

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688?style=flat-square&logo=fastapi&logoColor=white)
![yt-dlp](https://img.shields.io/badge/yt--dlp-engine-FF0000?style=flat-square&logo=youtube&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?style=flat-square&logo=docker&logoColor=white)
![Vercel](https://img.shields.io/badge/Vercel-lite%20mode-000000?style=flat-square&logo=vercel&logoColor=white)
![No Ads](https://img.shields.io/badge/Ads-none-success?style=flat-square)
![Tests](https://img.shields.io/badge/tests-pytest%20%2B%20mocked%20yt--dlp-blue?style=flat-square&logo=pytest&logoColor=white)

A clean, **no-ads** media downloader for content **you own or have the right to
download** — your own uploads, Creative Commons / public-domain media, or media
whose licence permits downloading. Paste a supported link, preview the title,
thumbnail and available formats, pick a quality (up to the best the source
offers) or MP3 audio, and download the finished file. No popups, no fake
download buttons, no redirect chains.

Built by **Pawan Kumar (Its2Pawan) — Vibe Coder**.

> **Deploy truth, up front:** there are two modes. **Vercel lite mode** runs
> the black-theme frontend plus small Python serverless functions (`api/`) on
> Vercel: link preview (`POST /api/info`) and a direct-format download
> redirect (`GET /api/download`) are attempted there, with real limits — no
> job queue, no stream merging, and no MP3 conversion (audio stays in the
> source's native format). **Docker full mode** runs the FastAPI backend with
> the background queue, ffmpeg merging and true MP3 extraction on a VPS,
> Render, Railway or Fly.io. See
> [Deployment: Vercel lite mode vs Docker full mode](#deployment-vercel-lite-mode-vs-docker-full-mode).

## Features

- **No ads, no popups, no fake buttons.** One page, one job, in a pure
  black theme (near-black background, white text, hairline borders).
- **Two run modes** — Vercel lite mode (serverless preview + direct download
  redirect, honest limits below) and Docker full mode (background queue,
  ffmpeg merge, true MP3). The page works against either.
- **API docs page** at [`/api/docs`](#api-documentation) on the deployed site,
  documenting every endpoint, parameter and error shape.
- **Preview before download** — title, uploader, thumbnail, duration and the
  real format list from the source (`POST /api/info`).
- **Quality choice** — `best`, `1080p`, `720p`, `480p`, `360p`, or a specific
  `format_id` from the preview. Video and audio streams are merged with
  ffmpeg when the source serves them separately.
- **MP3 audio** — `quality: "audio"` extracts the best audio track and
  converts it to MP3 with ffmpeg.
- **Background job queue** — downloads run in a worker pool, not inside the
  HTTP request. The UI polls job status and shows live progress; extra jobs
  wait as `queued` instead of failing.
- **Allowlist + SSRF protection** — only supported public sites are accepted.
  localhost, private/link-local/reserved IPs (including cloud metadata
  endpoints), embedded credentials, non-standard ports and non-http(s)
  schemes are rejected before yt-dlp ever runs.
- **No stream-URL leaking** — direct CDN stream URLs and server file paths are
  never returned by the API; files are served only through the job endpoint.
- **Rate limiting** per IP, duration and file-size caps, and automatic expiry
  cleanup of finished files.
- **Tested without network** — pytest contract tests mock yt-dlp, so CI never
  downloads real media. The Vercel lite helpers have their own mocked unit
  tests in `tests/test_vercel_api.py`.

## Supported sites

Only these domains (and their subdomains) are accepted; everything else is
rejected with `422`:

| Site | Domains |
|---|---|
| YouTube | `youtube.com`, `youtu.be` |
| Instagram | `instagram.com` |
| Facebook | `facebook.com`, `fb.watch` |
| TikTok | `tiktok.com` |
| X / Twitter | `x.com`, `twitter.com` |
| Vimeo | `vimeo.com` |
| Dailymotion | `dailymotion.com` |
| Twitch | `twitch.tv` |
| Reddit | `reddit.com` |

Playlists: only the first entry is processed. Private, login-walled,
paywalled or DRM-protected media is **not** bypassed — it fails with a clear
error. See [Legal and copyright](#legal-and-copyright).

## Architecture

The diagram below is Docker full mode. In Vercel lite mode the same frontend
calls the serverless functions in `api/` (`health.py`, `info.py`,
`download.py`) on the same origin instead: preview is extracted on the spot
and the download is a redirect to a direct source format — there is no
worker, queue or stored file.

```text
+---------------------+        HTTPS         +------------------------------+
|  Browser            | -------------------> |  Frontend (static, black)    |
|  paste link, pick   |   /api/info          |  frontend/  ->  Vercel       |
|  quality, poll job  |   /api/jobs          |  HTML + CSS + vanilla JS     |
+----------+----------+   /api/jobs/{id}     +---------------+--------------+
           |              /api/jobs/{id}/file                |
           |                                                 | apiBase in
           |            apiBase = Docker backend URL          | assets/js/config.js
           |            (lite mode: same-origin api/*.py)     | (default "/api")     
           v                                                 v
+--------------------------------------------------------------------------+
|  Backend (Docker)  ->  VPS / Render / Railway / Fly.io                   |
|                                                                          |
|  FastAPI app (backend/app/main.py)                                       |
|    |-- security.py   domain allowlist, SSRF guard, rate limiter          |
|    |-- /api/info     yt-dlp metadata (no download, URLs sanitised)       |
|    |-- jobs.py       in-memory job store (single process)                |
|    |-- worker queue  thread pool, MAX_CONCURRENT_DOWNLOADS at a time     |
|    `-- downloader.py yt-dlp download + ffmpeg merge / MP3 extraction     |
|                                                                          |
|  downloads/ volume   finished files, served via /api/jobs/{id}/file,     |
|                      expired files cleaned up automatically              |
+--------------------------------------------------------------------------+
```

Request flow:

1. `POST /api/info` validates the URL, asks yt-dlp for metadata only, and
   returns title/thumbnail/duration/formats (stream URLs stripped).
2. `POST /api/jobs` creates a job (`202`) and enqueues it. The HTTP request
   returns immediately; the worker downloads in the background.
3. The frontend polls `GET /api/jobs/{id}` for `status` and `progress`
   (`queued -> downloading -> processing -> done`, or `error` / `cancelled`).
4. When `status` is `done`, `download_url` points to
   `GET /api/jobs/{id}/file`, which streams the file as an attachment.

### Quality and MP3 (Docker full mode)

| `quality` value | What the worker fetches |
|---|---|
| `best` (default) | Best video + best audio, merged to MP4 where possible |
| `1080p` / `720p` / `480p` / `360p` | Best video at or below that height + best audio |
| `audio` | Best audio track, converted to **MP3** via ffmpeg |
| `format_id` (optional) | That exact format from `/api/info`; wins over `quality` |

Actual availability depends on the source: a 480p upload has no 1080p stream,
and some sites serve a single combined file. `MAX_DURATION_SECONDS` and
`MAX_FILE_SIZE_MB` caps still apply to every job.

### Queue behaviour (Docker full mode)

- Jobs are processed by a fixed worker pool
  (`MAX_CONCURRENT_DOWNLOADS`, default `2`). Additional jobs stay `queued`.
- The same job never runs twice; deleting a running job cancels it and the
  worker discards partial files.
- Finished files expire after `FILE_EXPIRY_HOURS` (default `24`) and are
  deleted by a cleanup sweep.
- The job store is **in-memory and single-process**: restarting the backend
  forgets job records (files on the volume remain until expiry cleanup).
  Run one backend instance, or move the store/queue to Redis before scaling
  horizontally.
- `GET /api/health` reports `worker_available`. If it is `false`, the API is
  up but no worker is wired in and jobs will stay `queued` — check backend
  logs before debugging the frontend.

## Quick start (local)

Requirements: Python 3.10+ and `ffmpeg` on PATH (needed to merge audio+video
and to extract MP3).

```bash
# 1. Backend
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
# health check: http://localhost:8000/api/health

# 2. Frontend (new terminal, from the project root)
python3 -m http.server 5500 --directory frontend
# open http://localhost:5500
```

For split local dev, set `apiBase` in `frontend/assets/js/config.js` to
"http://localhost:8000/api"` (the default `"/api"` assumes the same-origin
Vercel lite functions), and make sure `CORS_ORIGINS` includes `http://localhost:5500`.
Helper scripts are also provided: `./scripts/run-local.sh` and
`./scripts/run-docker.sh`.

### Docker (backend)

```bash
cp .env.example .env     # edit CORS_ORIGINS etc. before production use
docker compose up --build -d
curl http://localhost:8000/api/health
```

The image (`Dockerfile`, Python 3.12 slim) includes ffmpeg, runs as a
non-root user, exposes port `8000`, and stores downloads in the named volume
`its2pawan-downloader-downloads` so files survive container rebuilds.

## Configuration

Copy `.env.example` to `.env` for Docker/local runs. Never commit a real
`.env` or a cookies file.

| Variable | Default | Meaning |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Backend bind address (Docker/scripts; many PaaS inject `PORT`) |
| `APP_MODULE` | `backend.app.main:app` | Uvicorn entrypoint |
| `CORS_ORIGINS` | local dev origins | Comma-separated frontend origins allowed to call the API. In production set your real Vercel domain, e.g. `https://your-app.vercel.app`. Avoid `*`. |
| `DOWNLOAD_DIR` | `backend/downloads` (`/app/downloads` in Docker) | Where finished files live. Point it at a persistent volume in production. |
| `MAX_FILE_SIZE_MB` | `500` | Reject/abort downloads above this size |
| `MAX_DURATION_SECONDS` | `7200` (2 hours) | Reject media longer than this |
| `RATE_LIMIT_REQUESTS` | `30` | Per-IP requests per window on `/api/*` (health excluded) |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Rate-limit window |
| `MAX_CONCURRENT_DOWNLOADS` | `2` | Worker threads downloading at once (clamped 1-8) |
| `FILE_EXPIRY_HOURS` | `24` | How long finished files are kept |
| `YTDLP_COOKIES_FILE` | _(unset)_ | Optional path to an operator-owned Netscape cookies file for sites that require login. Env-only, never accepted via the API, never commit it, never share it. |

Frontend runtime config lives in `frontend/assets/js/config.js`
(`apiBase`, `pollIntervalMs`, `requestTimeoutMs`); `frontend/config.example.js`
documents the same shape. Users can also override `apiBase` from the page's
Settings panel (stored in their browser's localStorage).

## API documentation

Base URL (local): `http://localhost:8000` · All bodies JSON · Errors:
`{"detail": "message"}` · Full contract: [`backend/API_CONTRACT.md`](backend/API_CONTRACT.md)

### `GET /api/health`

Not rate-limited. Use it for uptime checks and deploy health checks.

```bash
curl http://localhost:8000/api/health
```

```json
{"status":"ok","version":"1.0.0","yt_dlp_available":true,
 "worker_available":true,"jobs":3,"time":"2026-12-26T01:50:00+00:00"}
```

In Vercel lite mode `GET /api/health` answers from `api/health.py` with
`"mode": "vercel-lite"`, `"ffmpeg_available": false`,
`"conversion_available": false` and `"worker_available": false`, so clients
can tell the two modes apart. The human-readable reference for all of this
is served by the site itself at `GET /api/docs`
(`frontend/api-docs.html`, rewritten in `vercel.json`).

### `GET /api/download` — direct download redirect (Vercel lite mode)

```bash
curl -I "https://your-app.vercel.app/api/download?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DVIDEO_ID&quality=720"
```

Lite mode only. `quality` is `144`, `240`, `360`, `480`, `720`, `1080` or
`mp3-128`, `mp3-192`, `mp3-320` (default `720`). On success the function
answers `302` to the best direct format URL from the source: for video the
best progressive (video + audio) file at or below the requested height,
because there is no ffmpeg on Vercel to merge separate streams. For
`mp3-*` qualities it redirects to the best native audio near that bitrate —
it is **not** converted to MP3 and may arrive as m4a, webm or opus (the
`X-Its2Pawan-Audio: native-format-no-mp3-conversion` response header says so
plainly). Errors are clean JSON (`{"error": "...", "code": "..."}`), never a
raw 502. In Docker full mode use `POST /api/jobs` instead, which queues the
download, merges streams and converts real MP3 files.

### `POST /api/info` — preview metadata and formats

```bash
curl -X POST http://localhost:8000/api/info \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=VIDEO_ID"}'
```

```json
{"id":"VIDEO_ID","title":"...","uploader":"...","thumbnail":"https://...",
 "duration":212,"view_count":12345,"webpage_url":"https://...",
 "extractor":"Youtube",
 "formats":[{"format_id":"137","ext":"mp4","resolution":"1920x1080",
   "width":1920,"height":1080,"fps":30,"vcodec":"avc1...","acodec":"none",
   "filesize":50000000,"format_note":"1080p","tbr":2500.0}]}
```

Direct stream URLs are never included. Errors: `422` unsupported/invalid/
too-long link or extraction failure, `429` rate limit, `503` yt-dlp missing.

### `POST /api/jobs` — create a download job (`202`)

```bash
# 720p video
curl -X POST http://localhost:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=VIDEO_ID","quality":"720p"}'

# MP3 audio
curl -X POST http://localhost:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=VIDEO_ID","quality":"audio"}'

# Exact format from /api/info (format_id wins over quality)
curl -X POST http://localhost:8000/api/jobs \
  -H "Content-Type: application/json" \
  -d '{"url":"https://www.youtube.com/watch?v=VIDEO_ID","format_id":"137"}'
```

`quality` is one of `best` (default), `1080p`, `720p`, `480p`, `360p`,
`audio`. Response is the job object:

```json
{"id":"a1b2c3...","url":"https://...","quality":"720p","format_id":null,
 "status":"queued","progress":0.0,"title":null,"thumbnail":null,
 "duration":null,"ext":null,"file_name":null,"file_size":null,
 "error":null,"download_url":null,
 "created_at":"2026-12-26T01:50:00+00:00","updated_at":"2026-12-26T01:50:00+00:00"}
```

`progress` is 0-100. `download_url` is set only when `status` is `done`.
The server-side file path is never exposed.

### `GET /api/jobs/{id}` — poll status

```bash
curl http://localhost:8000/api/jobs/JOB_ID
```

`404` for an unknown id. Poll every 1-2 seconds until `done` or `error`.

### `GET /api/jobs/{id}/file` — download the finished file

```bash
curl -OJ http://localhost:8000/api/jobs/JOB_ID/file
```

`200` file attachment with the original filename · `409` if not `done` yet ·
`404` unknown or expired.

### `GET /api/jobs` — list jobs

```bash
curl "http://localhost:8000/api/jobs?limit=50&offset=0&status=done"
```

Returns `{"jobs":[...],"total":123}`, newest first. `limit` is 1-200.

### `DELETE /api/jobs/{id}` — cancel and delete (`204`)

```bash
curl -X DELETE http://localhost:8000/api/jobs/JOB_ID
```

Deletes the record and its file. A running job is marked `cancelled` first so
the worker stops and discards partials.

### URL rules enforced on every request

- http/https only, ports 80/443 only, no embedded credentials, max 2048 chars
- host must be on the [supported-sites](#supported-sites) allowlist
- localhost, `*.local` / `*.internal`, and private, loopback, link-local,
  reserved or unspecified IP literals are blocked (SSRF guard) — including
  `169.254.169.254` cloud metadata endpoints
- per-IP rate limit on `/api/*` (health excluded), `429` with `Retry-After`

## Deployment: Vercel lite mode vs Docker full mode

### The two modes, honestly

**Vercel lite mode** is what a plain Vercel deploy gives you: the static
black-theme frontend plus the Python serverless functions in `api/`
(`health.py`, `info.py`, `download.py`, dependencies in the root
`requirements.txt`, `maxDuration: 30` in `vercel.json`). It tries to do two
things on the spot, inside one short serverless invocation:

- `POST /api/info` — fetch title, thumbnail and format list for a public link.
- `GET /api/download` — redirect the browser to a direct source format
  (best progressive video at or below the chosen height, or best native
  audio for the `mp3-*` qualities).

Its limits are real and are not hidden anywhere in the UI or API:

- **No job queue.** Nothing runs in the background; every request must
  finish inside the serverless time limit, and nothing is stored.
- **No merging.** Separate video-only and audio-only streams cannot be
  combined (no ffmpeg), so high qualities that only exist as split streams
  fall back to the best progressive file, which is often 360p/720p.
- **No MP3 conversion.** `mp3-128/192/320` selects native audio near that
  bitrate; the file may be m4a, webm or opus, not an MP3.
- **Platform bot-checks can block it.** Serverless egress IPs are shared and
  datacenter ranges are frequently challenged: YouTube in particular may
  answer "sign in to confirm you are not a bot", and Instagram/Facebook may
  demand login. For YouTube, lite mode automatically retries several
  legitimate yt-dlp player clients (`default`, `ios_producer`,
  `android_vr`, `android`, `ios`, `tv`, `mweb`, `web_safari`) inside the
  serverless time budget. Lite mode has no cookies and no bypass of any
  kind, so if every client is bot-checked the link fails with a clean
  `503 platform_blocked` message instead of a file. That is the server IP
  being blocked, not a problem with the link.
  The same link may work in Docker full mode from a different IP, or not at
  all if the platform insists on login — private, login-walled and
  DRM-protected media is never bypassed in either mode.

**Docker full mode** is the complete product: the FastAPI backend
(`backend/`) with the background worker queue, progress polling, ffmpeg
merging of split streams, true MP3 extraction, file expiry cleanup and the
`/api/jobs` endpoints. It needs a long-running container with a writable
downloads volume, which is why it runs on a VPS, Render, Railway or Fly.io
rather than Vercel serverless (short execution limits, ephemeral read-only
filesystem, no persistent volume, no ffmpeg by default).

```text
Vercel lite mode:  frontend/ + api/*.py        ->  Vercel (one deploy)
Docker full mode:  frontend/ -> Vercel, backend (Dockerfile) -> VPS / Render / Railway / Fly.io
```

### 1. Deploy Vercel lite mode

`vercel.json` already sets `outputDirectory: frontend`, clean URLs,
security headers, long-lived caching for `/assets/*`, the `/api/docs`
rewrite to `frontend/api-docs.html`, and `api/*.py` functions with
`maxDuration: 30`. The root `requirements.txt` installs yt-dlp for the
functions; keep it current, because extractor fixes ship in yt-dlp
releases.

1. Import the repo in Vercel (framework preset: Other / static). No build
   command is needed; the Python functions in `api/` are detected
   automatically.
2. Keep `apiBase: "/api"` in `frontend/assets/js/config.js` so the page
   calls the same-origin lite functions.
3. Redeploy and verify `GET /api/health` returns `"mode": "vercel-lite"`,
   then open `/api/docs` and test `POST /api/info` with a public link of
   your own content. If YouTube answers with a bot-check error, that is the
   known lite-mode limit above, not a broken deploy.

**Fork sync note.** The live frontend deployment tracks a fork of this
repository (the ALLAY-XD-20 fork), not necessarily this repo's latest
commit. After pushing changes here, sync the fork (GitHub: fork page ->
Sync fork -> Update branch) and let Vercel redeploy, or trigger a redeploy
from the Vercel dashboard; otherwise the live site keeps serving the older
frontend and `api/` functions even though this repo is up to date. The same
applies in reverse: check which repo and branch the Vercel project is
connected to before debugging a "my change is not live" report.

### 2. Deploy the Docker backend (full mode, pick one)

All options run the same `Dockerfile`. Set at minimum
`CORS_ORIGINS=https://your-app.vercel.app` and give `DOWNLOAD_DIR` persistent
storage where the platform supports it; without a volume, finished files
disappear on restart/redeploy (jobs are in-memory anyway).

**VPS (any provider, Docker):**

```bash
git clone <your-repo-url> && cd its2pawan-downloader
cp .env.example .env        # set CORS_ORIGINS to your Vercel domain
docker compose up --build -d
curl http://localhost:8000/api/health
```

Put a reverse proxy with HTTPS (Caddy, nginx + Let's Encrypt, Cloudflare
Tunnel, etc.) in front of port `8000` — browsers will block an HTTPS page
calling a plain-HTTP API.

**Render:** New -> Web Service -> deploy from your repo with the Docker
runtime (root `Dockerfile`). Add env vars (`CORS_ORIGINS`, limits). Attach a
persistent disk mounted at `/app/downloads` if you need files to survive
deploys. Health check path: `/api/health`. Note free instances sleep and have
ephemeral disks — downloads in progress will die when the instance sleeps.

**Railway:** New Project -> Deploy from repo (it detects the `Dockerfile`).
Add the env vars, generate a public domain for the service, and add a volume
mounted at `/app/downloads` for persistence.

**Fly.io:** `fly launch` from the project root (it uses the `Dockerfile`),
then `fly volumes create downloads` and mount it at `/app/downloads` in
`fly.toml`, set secrets with `fly secrets set CORS_ORIGINS=...`, and
`fly deploy`. Keep a single machine running: the job store is in-memory, so
multiple machines would each see different jobs.

### 3. Point the frontend at the Docker backend

Set in `frontend/assets/js/config.js`:

```js
window.APP_CONFIG = { apiBase: "https://api.your-domain.com/api", ... };
```

and add your Vercel origin to the backend's `CORS_ORIGINS`. This switches
the page from lite mode to the full queue/merge/MP3 backend; the `/api/docs`
page stays available either way. Do not add a blanket `/api/*` rewrite in
`vercel.json` pointing at a placeholder host: it would shadow the lite
functions and the `/api/docs` rewrite. Redeploy (syncing the fork first if
that is what Vercel tracks, per the note above), then verify
`GET /api/health` returns `"worker_available": true` before testing a real
download of your own content.

### Production checklist

- [ ] Backend behind HTTPS; `CORS_ORIGINS` contains only your real frontend
      origin(s), not `*`
- [ ] `DOWNLOAD_DIR` on a persistent volume with enough disk; expiry cleanup on
- [ ] Sensible caps: `MAX_FILE_SIZE_MB`, `MAX_DURATION_SECONDS`,
      `RATE_LIMIT_*`, `MAX_CONCURRENT_DOWNLOADS` for your server size
- [ ] Single backend instance (in-memory jobs) unless you move state to Redis
- [ ] yt-dlp kept up to date — sites change often; rebuild the image regularly
- [ ] `.env` and any cookies file are **not** committed to git
- [ ] You have read [Legal and copyright](#legal-and-copyright) and your use
      case is lawful where you operate it

## Security notes

- Domain allowlist + SSRF guard run before yt-dlp on both `/api/info` and
  `/api/jobs`, and the worker re-validates before downloading.
- No DRM circumvention, no login automation, no cookie extraction from
  browsers, no bot-check bypass. The only cookie support is an optional
  operator-owned `YTDLP_COOKIES_FILE` set via environment, and only in
  Docker full mode; the Vercel lite functions use no cookies at all. The
  lite download redirect re-validates its target host, so a source cannot
  bounce the browser to a private or metadata address.
- Format metadata returned to clients has stream URLs stripped; finished
  files are served only from inside `DOWNLOAD_DIR` (path-traversal guard),
  and server paths are never exposed in job objects.
- There is no user authentication built in. If you expose this publicly, put
  it behind your own auth/reverse-proxy rules and keep the rate limits on —
  an open downloader will be abused and can get your server IP rate-limited
  or banned by source sites.

## Tests

Contract tests mock yt-dlp (no network, no real downloads) and patch the
worker enqueue, so they are safe anywhere:

```bash
pip install -r backend/requirements.txt -r tests/requirements-test.txt
python -m pytest tests -q
```

Coverage: health shape, `/api/info` with mocked yt-dlp (including stream-URL
sanitisation and storyboard filtering), extractor failure and too-long media,
job create/status/list/file-not-ready/delete, `audio` (MP3) quality,
`format_id` passthrough, unsupported/lookalike domain blocks, and SSRF blocks
(localhost, private IPs, cloud metadata, credentials, ports, schemes) at both
API and unit level. If the backend is not built yet, API tests skip with a
clear reason instead of erroring.

`tests/test_vercel_api.py` covers the Vercel lite functions the same way:
the pure helpers of `api/health.py`, `api/info.py` and `api/download.py`
(`health_payload`, `validate_url`, `platform_name`, `map_extract_error`,
`info_payload`, `parse_quality`, `pick_video_format`, `pick_audio_format`,
redirect-target guard, rate limiter) against mocked data, including the
bot-check error mapping and the no-stream-URL-leak rule for info payloads.
No test performs a real extraction or download.

## Project structure

```text
its2pawan-downloader/
|-- api/                       Vercel lite serverless functions
|   |-- health.py              GET /api/health (mode: vercel-lite)
|   |-- info.py                POST /api/info (extract only, no download)
|   `-- download.py            GET /api/download (direct-format redirect)
|-- requirements.txt           yt-dlp for the api/ functions (Vercel)
|-- frontend/                  static black-theme site (Vercel)
|   |-- index.html
|   |-- api-docs.html          served at /api/docs (vercel.json rewrite)
|   |-- config.example.js      documented runtime config shape
|   `-- assets/
|       |-- css/style.css
|       |-- js/app.js
|       |-- js/config.js       apiBase etc. (edit for your deployment)
|       |-- favicon.svg
|       `-- og-cover.svg
|-- backend/
|   |-- API_CONTRACT.md        endpoint + worker contract
|   |-- requirements.txt       fastapi, uvicorn, pydantic, yt-dlp
|   |-- downloads/             finished files (volume in Docker)
|   `-- app/
|       |-- main.py            FastAPI app + routes (app object)
|       |-- security.py        allowlist, SSRF guard, rate limiter
|       |-- config.py          environment-driven settings
|       |-- jobs.py            in-memory job store
|       |-- worker.py          background queue / worker pool
|       `-- downloader.py      yt-dlp engine + ffmpeg merge/MP3
|-- tests/                     pytest tests (mocked yt-dlp; incl.
|                              test_vercel_api.py for the lite functions)
|-- Dockerfile                 backend image (includes ffmpeg)
|-- docker-compose.yml         backend service + downloads volume
|-- vercel.json                frontend hosting, api/ functions, /api/docs
|-- .env.example               every backend env var, documented
`-- scripts/                   run-local.sh, run-docker.sh
```

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Jobs stay `queued` forever | `worker_available:false` in `/api/health` — worker not wired/started; check backend logs. |
| Browser console CORS error | Frontend origin missing from backend `CORS_ORIGINS`, or `apiBase` points at the wrong host. |
| `422 Unsupported site` | Domain not on the allowlist (by design), or a lookalike/shortener domain. Use the canonical site URL. |
| `422 Could not read this link` | Private/login-walled/DRM media, removed video, or yt-dlp needs an update — rebuild the image. |
| `429 Too many requests` | Per-IP rate limit; wait for `Retry-After` or raise `RATE_LIMIT_REQUESTS`. |
| `409 File is not ready` | Job not `done` yet — keep polling `GET /api/jobs/{id}`. |
| Download works locally, fails or is limited on Vercel | Expected lite-mode limits: no queue/merge/MP3 conversion on serverless. Use Docker full mode for those (see Deployment). |
| `503 platform_blocked` / "not a bot" on Vercel | The platform (often YouTube) is bot-checking the serverless IP or demanding login. No cookies or bypass exist in lite mode; all legit player clients were already retried; another YouTube link will likely fail the same way. Use the Docker backend from a different IP (verify extraction from that host first — a VPS IP can be blocked too). |
| Audio file is m4a/webm, not MP3, on Vercel | Lite mode cannot convert audio (no ffmpeg); `mp3-*` picks native audio near that bitrate. True MP3 needs Docker full mode. |
| Live site does not show the latest change | Vercel tracks the fork: sync the fork and redeploy (see the fork sync note in Deployment). |
| MP3/merge fails locally | `ffmpeg` not on PATH. Install it, or use the Docker image which includes it. |
| Files vanish after redeploy | `DOWNLOAD_DIR` not on a persistent volume on your platform. |

## Legal and copyright

**Only download content you own or have the right to download** — for example
your own uploads, public-domain works, Creative Commons media whose licence
permits it, or content the rights holder has authorised you to copy.

- This tool does not bypass DRM, paywalls, login walls or other technical
  protection measures, and must not be modified or used to do so.
- Downloading copyrighted media without permission may violate copyright law
  and the terms of service of the source platform. You are responsible for
  checking both before downloading anything.
- Do not redistribute downloaded content unless you hold the rights to do so.
- If you operate a public instance, you are responsible for how it is used:
  publish a contact/takedown process, respect rights-holder requests, and
  comply with the laws of your jurisdiction. The operator, not the author,
  is liable for misuse of a deployed instance.
- yt-dlp and ffmpeg are separate open-source projects used as libraries/tools;
  this project is not affiliated with YouTube, Instagram, Facebook, TikTok,
  X, Vimeo, Dailymotion, Twitch, Reddit, or Vercel. All trademarks belong to
  their owners.

No ads are served by this software. If you fork it, keep it that way — and
keep the copyright rules above intact.

## Author

**Pawan Kumar (Its2Pawan) — Vibe Coder**
GitHub: [@Its2Pawan](https://github.com/Its2Pawan)
