"""POST /api/info {"url": "..."} — Vercel serverless, yt-dlp extract only.

Lite mode: no download, no ffmpeg, no merging/conversion, no cookies, no
login/DRM bypass. Only public links on the allowlist (kept in sync with
backend/app/security.py — this file is self-contained because each Vercel
Python function is deployed on its own).

Errors are always clean JSON {"error": <human message>, "code": ...} with a
proper 4xx/503 status — never a raw 502 — so the frontend (app.js apiFetch,
which reads data.error) always shows a human message.
"""

from __future__ import annotations

import ipaddress
import json
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

# --- allowlist: mirror of backend/app/security.py ALLOWED_DOMAINS ---
ALLOWED_DOMAINS = frozenset(
    {
        "youtube.com", "youtu.be", "instagram.com", "facebook.com",
        "fb.watch", "tiktok.com", "x.com", "twitter.com", "vimeo.com",
        "dailymotion.com", "twitch.tv", "reddit.com",
    }
)
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".home", ".lan")
PLATFORM_NAMES = {
    "youtube.com": "YouTube", "youtu.be": "YouTube",
    "instagram.com": "Instagram", "facebook.com": "Facebook",
    "fb.watch": "Facebook", "tiktok.com": "TikTok", "x.com": "X (Twitter)",
    "twitter.com": "X (Twitter)", "vimeo.com": "Vimeo",
    "dailymotion.com": "Dailymotion", "twitch.tv": "Twitch",
    "reddit.com": "Reddit",
}
SOCKET_TIMEOUT = 4          # per-connection yt-dlp timeout (seconds)
EXTRACT_TIMEOUT = 24        # whole-extract guard; function maxDuration is 30
YOUTUBE_ATTEMPT_TIMEOUT = 7  # per player-client try, inside EXTRACT_TIMEOUT
# yt-dlp 2026.12.12 supported player_client values, best-first for a
# datacenter IP with no JS runtime and no cookies/PO token: default
# (visionos JS-less), android_vr (progressive), ios_producer (no PO token
# required), then the remaining legit clients. One client bot-blocked ->
# next client; never cookies/login/PO-token bypass.
YOUTUBE_CLIENTS = (
    "default", "ios_producer", "android_vr", "android",
    "ios", "tv", "mweb", "web_safari",
)
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be")
# Failures another player client cannot fix: stop instead of burning budget.
_TERMINAL_CODES = {"private_media", "drm_protected", "media_unavailable",
                   "unsupported_url", "no_media"}
MAX_BODY_BYTES = 16 * 1024
RATE_LIMIT, RATE_WINDOW = 30, 60  # per IP, best-effort per warm instance


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _is_private_or_reserved(host: str) -> bool:
    if host in {"localhost", "broadcasthost"} or host.endswith(_BLOCKED_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def validate_url(url) -> str:
    """Same rules as backend/app/security.py: allowlist + SSRF guard."""
    if not isinstance(url, str) or not url.strip():
        raise ApiError(400, "url_required", "Please paste a video link first.")
    url = url.strip()
    if len(url) > 2048:
        raise ApiError(400, "url_too_long", "That link is too long.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ApiError(400, "bad_scheme", "Only http and https links are supported.")
    if parsed.username or parsed.password:
        raise ApiError(400, "bad_url", "Links with embedded credentials are not allowed.")
    try:
        port = parsed.port
    except ValueError:
        raise ApiError(400, "bad_url", "That link looks invalid.")
    if port is not None and port not in {80, 443}:
        raise ApiError(400, "bad_port", "Only standard web ports (80/443) are allowed.")
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise ApiError(400, "bad_url", "That link has no host.")
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        raise ApiError(400, "bad_url", "That link's host is invalid.")
    if _is_private_or_reserved(host):
        raise ApiError(400, "blocked_host", "Local and private network links are blocked.")
    if not any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS):
        raise ApiError(
            422, "unsupported_site",
            "Unsupported site. Supported: YouTube, Instagram, Facebook, "
            "TikTok, X/Twitter, Vimeo, Dailymotion, Twitch and Reddit.",
        )
    return url


def platform_name(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for domain, name in PLATFORM_NAMES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return "Web link"


_hits: dict = defaultdict(deque)
_hits_lock = threading.Lock()


def check_rate_limit(ip: str) -> None:
    now = time.monotonic()
    with _hits_lock:
        bucket = _hits[ip]
        while bucket and bucket[0] <= now - RATE_WINDOW:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT:
            raise ApiError(429, "rate_limited",
                           "Too many requests. Please wait a minute and try again.")
        bucket.append(now)


class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _is_youtube(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _YOUTUBE_HOSTS)


def _has_usable_format(info: dict) -> bool:
    """True if a direct format exists that info/download can actually use.

    Some YouTube clients return only storyboard thumbnails once PO-token /
    JS-signature formats are skipped; that is not a usable success.
    """
    for fmt in info.get("formats") or []:
        if not fmt.get("url") or fmt.get("protocol") not in (None, "http", "https"):
            continue
        if fmt.get("ext") in ("mhtml", "jpg", "png", "webp") or fmt.get("has_drm"):
            continue
        height, width = fmt.get("height"), fmt.get("width")
        effective = min(width, height) if width and height else height
        if effective and effective >= 144:
            return True
        if fmt.get("vcodec") == "none" and (fmt.get("abr") or fmt.get("tbr")):
            return True
    return bool(info.get("url"))


def _extract_once(url: str, client: str | None = None) -> dict:
    import yt_dlp  # deferred: keeps cold start + unit tests light

    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": SOCKET_TIMEOUT,
        "retries": 0,  # fail fast + clean error beats a hang
        "extractor_retries": 0,
        "logger": _SilentLogger(),
        "nocheckcertificate": False,
        # No cookiefile / username / password / PO token: public links only.
    }
    if client:
        opts["extractor_args"] = {"youtube": {"player_client": [client]}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ApiError(422, "no_media", "No downloadable media was found at that link.")
    if info.get("_type") == "playlist" or info.get("entries"):
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ApiError(422, "no_media", "That playlist/link has no playable media.")
        info = entries[0]
    if client and not _has_usable_format(info):
        raise ApiError(503, "platform_blocked",
                       "YouTube returned no usable format for this server.")
    return info


def _extract(url: str) -> dict:
    """Single extract; YouTube tries each player client until one works."""
    if not _is_youtube(url):
        return _extract_once(url)
    deadline = time.monotonic() + EXTRACT_TIMEOUT
    last_error: Exception | None = None
    for client in YOUTUBE_CLIENTS:
        remaining = deadline - time.monotonic()
        if remaining < 1.5:
            break
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            return pool.submit(_extract_once, url, client).result(
                timeout=min(YOUTUBE_ATTEMPT_TIMEOUT, remaining))
        except FutureTimeout as exc:
            last_error = exc
        except Exception as exc:  # bot-block / format / network: next client
            last_error = exc
            if map_extract_error(exc, url).code in _TERMINAL_CODES:
                raise
        finally:
            pool.shutdown(wait=False)
    if last_error is not None:
        raise last_error
    raise ApiError(503, "upstream_timeout",
                   "YouTube took too long to respond. Please try again.")


def map_extract_error(exc: Exception, url: str) -> ApiError:
    """Turn yt-dlp/platform failures into clean human JSON errors (never 502)."""
    if isinstance(exc, ApiError):
        return exc
    text = str(exc).lower()
    platform = platform_name(url)
    if "drm" in text:
        return ApiError(422, "drm_protected",
                        "This media is DRM-protected and cannot be downloaded.")
    if any(k in text for k in ("private video", "private account", "this account is private")):
        return ApiError(403, "private_media",
                        f"This {platform} post is private, so it cannot be fetched.")
    if any(k in text for k in (
        "login required", "log in", "sign in", "cookies", "not a bot",
        "captcha", "age-restricted", "confirm your age", "rate-limit",
        "rate limit", "too many requests", "http error 429", "http error 401",
        "http error 403", "blocked",
    )):
        return ApiError(
            503, "platform_blocked",
            f"{platform} is bot-checking this server's IP and asking it to "
            "sign in, so the link could not be fetched here even though it "
            "may be public. This is not a problem with your link; please do "
            "not share login or cookies. Other supported sites may still "
            "work, and YouTube needs the full Docker/VPS backend.",
        )
    if any(k in text for k in (
        "unavailable", "removed", "deleted", "does not exist", "not found",
        "http error 404", "no longer available",
    )):
        return ApiError(404, "media_unavailable",
                        "That media is unavailable, removed, or the link is wrong.")
    if "requested format is not available" in text or "no video formats" in text:
        return ApiError(
            503, "platform_blocked",
            f"{platform} returned no usable format for this server "
            "(its IP/client is restricted). This is not a problem with "
            "your link; please do not share login or cookies. YouTube "
            "needs the full Docker/VPS backend.",
        )
    if any(k in text for k in ("unsupported url", "no suitable extractor")):
        return ApiError(422, "unsupported_url",
                        "That link type is not supported. Try a direct public post/video link.")
    if any(k in text for k in ("timed out", "timeout", "connection", "network", "temporarily",
        "ssl", "certificate")):
        return ApiError(503, "upstream_timeout",
                        f"{platform} took too long to respond. Please try again.")
    return ApiError(503, "extract_failed",
                    f"Could not fetch info from {platform} right now. "
                    "Check the link is public and try again.")


def extract_info(url: str) -> dict:
    """extract_info with a hard timeout guard around yt-dlp."""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(_extract, url).result(timeout=EXTRACT_TIMEOUT)
    except FutureTimeout:
        raise ApiError(503, "upstream_timeout",
                       f"{platform_name(url)} took too long to respond. Please try again.")
    except ApiError:
        raise
    except Exception as exc:  # yt-dlp DownloadError and friends
        raise map_extract_error(exc, url)
    finally:
        pool.shutdown(wait=False)


# --- endpoint-specific below ---


def _format_summary(fmt: dict) -> dict:
    # Portrait reels are e.g. 720x1280: quality height is the short side
    # (720), otherwise app.js greys out every 144-1080 chip. Real height
    # stays available as real_height; resolution keeps true dimensions.
    real_height, width = fmt.get("height"), fmt.get("width")
    height = min(width, real_height) if width and real_height else real_height
    return {
        "format_id": fmt.get("format_id"),
        "ext": fmt.get("ext"),
        "height": height,
        "real_height": real_height,
        "width": width,
        "resolution": f"{width}x{real_height}" if width and real_height else None,
        "fps": fmt.get("fps"),
        "vcodec": fmt.get("vcodec"),
        "acodec": fmt.get("acodec"),
        # codec None = unknown (Instagram muxed mp4s); only "none" means absent
        "has_video": fmt.get("vcodec") != "none",
        "has_audio": fmt.get("acodec") != "none",
        "abr": fmt.get("abr"),
        "tbr": fmt.get("tbr"),
        "filesize": fmt.get("filesize") or fmt.get("filesize_approx"),
        "format_note": fmt.get("format_note"),
        "protocol": fmt.get("protocol"),
    }


def info_payload(url: str, info: dict) -> dict:
    """Shape matched to frontend/assets/js/app.js showMedia()/extractHeights()."""
    formats = [_format_summary(f) for f in (info.get("formats") or [])
               if f.get("url") and f.get("protocol") in (None, "http", "https")
               and f.get("ext") not in ("mhtml", "jpg", "png", "webp")]
    formats.sort(key=lambda f: (f["height"] or 0, f["tbr"] or 0), reverse=True)
    heights = sorted({f["height"] for f in formats if f["has_video"] and f["height"]})
    thumbnail = info.get("thumbnail")
    if not thumbnail and info.get("thumbnails"):
        thumbnail = info["thumbnails"][-1].get("url")
    return {
        "id": info.get("id"),
        "title": info.get("title") or "Untitled media",
        "uploader": info.get("uploader") or info.get("channel"),
        "thumbnail": thumbnail,
        "duration": info.get("duration"),
        "view_count": info.get("view_count"),
        "webpage_url": info.get("webpage_url") or url,
        "platform": platform_name(url),          # app.js platformByName()
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "formats": formats[:60],                 # app.js extractHeights()
        "available_heights": heights,
        "audio_available": any(f["has_audio"] for f in formats),
        # False (e.g. YouTube DASH-only) = lite video redirect has NO audio;
        # frontend should warn / route to the full backend for merging.
        "progressive_available": any(f["has_video"] and f["has_audio"]
                                     for f in formats),
        "mode": "vercel-lite",
        "note": ("Lite mode: download redirects to the source's direct format. "
                 "Audio is the native format (no MP3 conversion on Vercel)."),
    }


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, err: ApiError) -> None:
        # app.js reads data.error first; detail/message kept for other clients.
        self._send_json(err.status, {"error": err.message, "detail": err.message,
                                     "message": err.message, "code": err.code})

    def do_POST(self) -> None:
        try:
            check_rate_limit(self.client_address[0] if self.client_address else "?")
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                raise ApiError(400, "bad_body", "Please send a JSON body like {\"url\": \"...\"}.")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8", "replace"))
            except (ValueError, UnicodeDecodeError):
                raise ApiError(400, "bad_json", "Request body must be valid JSON.")
            url = validate_url(data.get("url") if isinstance(data, dict) else None)
            self._send_json(200, info_payload(url, extract_info(url)))
        except ApiError as err:
            self._send_error(err)
        except Exception:  # last-resort guard: clean JSON, never a raw 502/crash page
            self._send_error(ApiError(503, "internal",
                                      "The server could not process that link. Please try again."))

    def do_GET(self) -> None:
        self._send_error(ApiError(405, "method_not_allowed",
                                  "Use POST /api/info with a JSON body {\"url\": \"...\"}."))

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")
        self.end_headers()

    def log_message(self, *args) -> None:
        pass
