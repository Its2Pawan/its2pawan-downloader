"""Unit tests for the Vercel lite-mode serverless functions in ``api/``.

These test the *pure helper functions* of ``api/health.py``, ``api/info.py``
and ``api/download.py`` (the actual names in those files: ``health_payload``,
``validate_url``, ``platform_name``, ``map_extract_error``, ``info_payload``,
``parse_quality``, ``pick_video_format``, ``pick_audio_format``,
``_validate_redirect_target``, ``check_rate_limit``) with mocked data only.

No network, no real yt-dlp extraction, no real downloads: ``extract_info``
is exercised by monkeypatching each module's ``_extract`` and
``health_payload`` by monkeypatching ``sys.modules["yt_dlp"]``.

The ``api/`` files are standalone Vercel functions (no package, no
``__init__.py``), so they are loaded by file path with importlib. If a file
is missing the tests for it skip with a clear reason instead of erroring.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
API_DIR = PROJECT_ROOT / "api"

YT_URL = "https://www.youtube.com/watch?v=mock123"
SECRET_STREAM = "https://rr1---sn-example.googlevideo.com/videoplayback?secret=SECRET"


def _load_api_module(name: str):
    path = API_DIR / f"{name}.py"
    if not path.is_file():
        pytest.skip(f"api/{name}.py not present yet (Vercel lite functions)")
    spec = importlib.util.spec_from_file_location(f"vercel_api_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def health():
    return _load_api_module("health")


@pytest.fixture(scope="module")
def info():
    return _load_api_module("info")


@pytest.fixture(scope="module")
def download():
    return _load_api_module("download")


@pytest.fixture(params=["info", "download"])
def shared(request, info, download):
    """info.py and download.py each carry their own copy of the shared
    helpers (self-contained Vercel functions), so test both copies."""
    return {"info": info, "download": download}[request.param]


def _fmt(**overrides):
    fmt = {
        "format_id": "18",
        "ext": "mp4",
        "url": "https://cdn.example.com/video.mp4",
        "protocol": "https",
        "width": 640,
        "height": 360,
        "fps": 30,
        "vcodec": "avc1.42001E",
        "acodec": "mp4a.40.2",
        "abr": 96.0,
        "tbr": 600.0,
        "filesize": 10_000_000,
        "format_note": "360p",
    }
    fmt.update(overrides)
    return fmt


# ---------------------------------------------------------------------------
# api/health.py — health_payload()
# ---------------------------------------------------------------------------
def test_health_payload_ok_with_mocked_yt_dlp(health, monkeypatch):
    fake = types.ModuleType("yt_dlp")
    fake.version = types.SimpleNamespace(__version__="2099.01.01")
    monkeypatch.setitem(sys.modules, "yt_dlp", fake)

    payload = health.health_payload()

    assert payload["status"] == "ok"
    assert payload["mode"] == "vercel-lite"
    assert payload["yt_dlp_available"] is True
    assert payload["yt_dlp_version"] == "2099.01.01"
    # Lite-mode sach: no ffmpeg, no conversion, no worker/queue on Vercel.
    assert payload["ffmpeg_available"] is False
    assert payload["conversion_available"] is False
    assert payload["worker_available"] is False
    assert payload["jobs"] == 0
    assert "GET /api/health" in payload["endpoints"]
    assert "POST /api/info" in payload["endpoints"]
    assert "GET /api/download" in payload["endpoints"]
    assert payload["time"]


def test_health_payload_degraded_without_yt_dlp(health, monkeypatch):
    # A None entry in sys.modules makes `import yt_dlp` raise ImportError.
    monkeypatch.setitem(sys.modules, "yt_dlp", None)

    payload = health.health_payload()

    assert payload["status"] == "degraded"
    assert payload["yt_dlp_available"] is False
    assert payload["yt_dlp_version"] is None
    assert payload["mode"] == "vercel-lite"


# ---------------------------------------------------------------------------
# Shared helpers: validate_url / platform_name / map_extract_error
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    [
        YT_URL,
        "https://youtu.be/mock123",
        "https://m.youtube.com/watch?v=mock123",
        "https://www.instagram.com/reel/abc123/",
        "https://fb.watch/abc123/",
        "http://vimeo.com/123456",
    ],
)
def test_validate_url_accepts_allowlisted(shared, url):
    assert shared.validate_url(f"  {url}  ") == url


@pytest.mark.parametrize(
    "url,code",
    [
        (None, "url_required"),
        ("", "url_required"),
        ("   ", "url_required"),
        (12345, "url_required"),
        ("ftp://www.youtube.com/watch?v=x", "bad_scheme"),
        ("javascript:alert(1)", "bad_scheme"),
        ("https://user:pass@www.youtube.com/watch?v=x", "bad_url"),
        ("https://www.youtube.com:8443/watch?v=x", "bad_port"),
        ("https://localhost/watch?v=x", "blocked_host"),
        ("https://127.0.0.1/watch?v=x", "blocked_host"),
        ("https://192.168.1.10/watch?v=x", "blocked_host"),
        ("https://169.254.169.254/latest/meta-data/", "blocked_host"),
        ("https://box.local/watch?v=x", "blocked_host"),
        ("https://example.com/video", "unsupported_site"),
        # Lookalike: allowlisted name as a subdomain of another host.
        ("https://youtube.com.evil.example/watch?v=x", "unsupported_site"),
    ],
)
def test_validate_url_rejects(shared, url, code):
    with pytest.raises(shared.ApiError) as excinfo:
        shared.validate_url(url)
    assert excinfo.value.code == code
    assert excinfo.value.status in {400, 422}
    assert excinfo.value.message  # human message for the frontend


def test_validate_url_rejects_too_long(shared):
    with pytest.raises(shared.ApiError) as excinfo:
        shared.validate_url("https://www.youtube.com/watch?v=" + "a" * 2100)
    assert excinfo.value.code == "url_too_long"


@pytest.mark.parametrize(
    "url,name",
    [
        (YT_URL, "YouTube"),
        ("https://youtu.be/mock123", "YouTube"),
        ("https://www.instagram.com/reel/abc/", "Instagram"),
        ("https://fb.watch/abc/", "Facebook"),
        ("https://x.com/user/status/1", "X (Twitter)"),
        ("https://old.reddit.com/r/x/comments/1/", "Reddit"),
        ("https://example.com/video", "Web link"),
    ],
)
def test_platform_name(shared, url, name):
    assert shared.platform_name(url) == name


@pytest.mark.parametrize(
    "text,status,code",
    [
        ("Sign in to confirm you're not a bot", 503, "platform_blocked"),
        ("ERROR: login required, use --cookies", 503, "platform_blocked"),
        ("HTTP Error 429: Too Many Requests", 503, "platform_blocked"),
        ("This is a private video", 403, "private_media"),
        ("This media is DRM protected", 422, "drm_protected"),
        ("Video unavailable. This video has been removed", 404, "media_unavailable"),
        ("Unsupported URL: https://www.youtube.com/feed", 422, "unsupported_url"),
        ("Connection timed out", 503, "upstream_timeout"),
        ("something entirely unexpected", 503, "extract_failed"),
    ],
)
def test_map_extract_error(shared, text, status, code):
    err = shared.map_extract_error(Exception(text), YT_URL)
    assert isinstance(err, shared.ApiError)
    assert err.status == status
    assert err.code == code
    assert err.message
    # Never a raw 502: lite mode always answers clean JSON errors.
    assert err.status != 502


def test_map_extract_error_passes_apierror_through(shared):
    original = shared.ApiError(422, "no_media", "No media.")
    assert shared.map_extract_error(original, YT_URL) is original


def test_extract_info_uses_mocked_extract(shared, monkeypatch):
    monkeypatch.setattr(shared, "_extract", lambda url: {"id": "mock123", "url": url})
    assert shared.extract_info(YT_URL) == {"id": "mock123", "url": YT_URL}


def test_extract_info_maps_mocked_failure(shared, monkeypatch):
    def boom(url):
        raise Exception("Sign in to confirm you're not a bot")

    monkeypatch.setattr(shared, "_extract", boom)
    with pytest.raises(shared.ApiError) as excinfo:
        shared.extract_info(YT_URL)
    assert excinfo.value.code == "platform_blocked"
    assert excinfo.value.status == 503


def test_check_rate_limit(shared, monkeypatch):
    monkeypatch.setattr(shared, "RATE_LIMIT", 2)
    shared._hits.pop("203.0.113.7", None)
    shared.check_rate_limit("203.0.113.7")
    shared.check_rate_limit("203.0.113.7")
    with pytest.raises(shared.ApiError) as excinfo:
        shared.check_rate_limit("203.0.113.7")
    assert excinfo.value.status == 429
    assert excinfo.value.code == "rate_limited"
    shared._hits.pop("203.0.113.7", None)


# ---------------------------------------------------------------------------
# api/info.py — info_payload() / _format_summary()
# ---------------------------------------------------------------------------
def _mock_info():
    return {
        "id": "mock123",
        "title": "Mock Video Title",
        "uploader": "Mock Uploader",
        "thumbnail": "https://i.ytimg.com/vi/mock123/hqdefault.jpg",
        "duration": 212,
        "view_count": 12345,
        "webpage_url": YT_URL,
        "extractor_key": "Youtube",
        "formats": [
            _fmt(format_id="137", height=1080, width=1920, acodec="none",
                 url=SECRET_STREAM, tbr=2500.0, format_note="1080p"),
            _fmt(format_id="18", height=360, url=SECRET_STREAM),
            _fmt(format_id="140", ext="m4a", height=None, width=None,
                 vcodec="none", abr=128.0, url=SECRET_STREAM),
            # No direct URL: must be dropped from the payload.
            _fmt(format_id="sb0", ext="mhtml", url=None, vcodec="none",
                 acodec="none", height=None),
        ],
    }


def test_info_payload_shape_and_no_stream_url_leak(info):
    payload = info.info_payload(YT_URL, _mock_info())

    assert payload["id"] == "mock123"
    assert payload["title"] == "Mock Video Title"
    assert payload["platform"] == "YouTube"
    assert payload["mode"] == "vercel-lite"
    assert payload["available_heights"] == [360, 1080]
    assert payload["audio_available"] is True
    format_ids = [f["format_id"] for f in payload["formats"]]
    assert "sb0" not in format_ids
    # Sorted tallest first; summaries carry no direct stream URL at all.
    assert format_ids[0] == "137"
    assert all("url" not in f for f in payload["formats"])
    assert "SECRET" not in json.dumps(payload)


def test_info_payload_defaults_and_thumbnail_fallback(info):
    payload = info.info_payload(
        YT_URL,
        {"thumbnails": [{"url": "https://img.example/small.jpg"},
                        {"url": "https://img.example/large.jpg"}],
         "formats": []},
    )
    assert payload["title"] == "Untitled media"
    assert payload["thumbnail"] == "https://img.example/large.jpg"
    assert payload["webpage_url"] == YT_URL
    assert payload["formats"] == []
    assert payload["available_heights"] == []
    assert payload["audio_available"] is False


def test_format_summary_flags(info):
    summary = info._format_summary(_fmt(height=720, width=1280))
    assert summary["resolution"] == "1280x720"
    assert summary["has_video"] is True
    assert summary["has_audio"] is True
    audio_only = info._format_summary(
        _fmt(vcodec="none", height=None, width=None, filesize=None,
             filesize_approx=3_400_000)
    )
    assert audio_only["has_video"] is False
    assert audio_only["has_audio"] is True
    assert audio_only["filesize"] == 3_400_000


# ---------------------------------------------------------------------------
# api/download.py — parse_quality / pick_*_format / redirect guard
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, ("video", 720)),
        ("", ("video", 720)),
        ("720", ("video", 720)),
        ("720p", ("video", 720)),
        ("1080", ("video", 1080)),
        ("144", ("video", 144)),
        ("mp3-192", ("audio", 192)),
        ("mp3-320", ("audio", 320)),
        ("audio-128", ("audio", 128)),
    ],
)
def test_parse_quality(download, raw, expected):
    assert download.parse_quality(raw) == expected


@pytest.mark.parametrize("raw", ["999", "720x", "mp3-999", "mp3-", "best", "audio"])
def test_parse_quality_rejects(download, raw):
    with pytest.raises(download.ApiError) as excinfo:
        download.parse_quality(raw)
    assert excinfo.value.status == 400
    assert excinfo.value.code == "bad_quality"


def test_pick_video_prefers_progressive_mp4_within_height(download):
    info_dict = {"formats": [
        _fmt(format_id="137", height=1080, width=1920, acodec="none"),  # over cap
        _fmt(format_id="136", height=720, width=1280, acodec="none"),   # video-only
        _fmt(format_id="18", height=360),                    # progressive MP4
    ]}
    picked = download.pick_video_format(info_dict, 720)
    # No ffmpeg merge on Vercel: a lower progressive file (with sound)
    # beats a taller silent video-only stream.
    assert picked["format_id"] == "18"


def test_pick_video_tallest_progressive_within_cap(download):
    info_dict = {"formats": [
        _fmt(format_id="18", height=360),
        _fmt(format_id="22", height=720, width=1280),
        _fmt(format_id="37", height=1080, width=1920),
    ]}
    assert download.pick_video_format(info_dict, 720)["format_id"] == "22"
    assert download.pick_video_format(info_dict, 1080)["format_id"] == "37"


def test_pick_video_quality_unavailable_lists_heights(download):
    info_dict = {"formats": [_fmt(format_id="137", height=1080, width=1920, acodec="none")]}
    with pytest.raises(download.ApiError) as excinfo:
        download.pick_video_format(info_dict, 720)
    assert excinfo.value.status == 404
    assert excinfo.value.code == "quality_unavailable"
    assert "1080p" in excinfo.value.message


def test_pick_video_skips_hls_and_drm(download):
    info_dict = {"formats": [
        _fmt(format_id="hls", height=720, protocol="m3u8_native"),
        _fmt(format_id="drm", height=720, has_drm=True),
        _fmt(format_id="18", height=360),
    ]}
    assert download.pick_video_format(info_dict, 720)["format_id"] == "18"


def test_pick_video_single_format_fallback(download):
    # Single-format extractors (some Facebook/Instagram links) expose only
    # a top-level url instead of a formats list.
    info_dict = {"url": "https://cdn.example.com/clip.mp4", "ext": "mp4",
                 "height": 480, "width": 854, "formats": []}
    picked = download.pick_video_format(info_dict, 720)
    assert picked["url"] == "https://cdn.example.com/clip.mp4"


def test_pick_video_no_format(download):
    with pytest.raises(download.ApiError) as excinfo:
        download.pick_video_format({"formats": []}, 720)
    assert excinfo.value.status == 404
    assert excinfo.value.code == "no_video_format"


def test_pick_audio_nearest_native_under_cap(download):
    info_dict = {"formats": [
        _fmt(format_id="139", ext="m4a", vcodec="none", height=None, abr=48.0),
        _fmt(format_id="140", ext="m4a", vcodec="none", height=None, abr=128.0),
        _fmt(format_id="251", ext="webm", vcodec="none", height=None, abr=160.0),
        _fmt(format_id="18", height=360, abr=96.0),  # progressive: not audio-only
    ]}
    picked = download.pick_audio_format(info_dict, 192)
    assert picked["format_id"] == "251"  # best native audio, NOT converted MP3
    assert picked["ext"] == "webm"


def test_pick_audio_above_cap_picks_smallest_known(download):
    info_dict = {"formats": [
        _fmt(format_id="a", ext="m4a", vcodec="none", height=None, abr=256.0),
        _fmt(format_id="b", ext="m4a", vcodec="none", height=None, abr=192.0),
    ]}
    assert download.pick_audio_format(info_dict, 128)["format_id"] == "b"


def test_pick_audio_no_format(download):
    info_dict = {"formats": [_fmt(format_id="137", acodec="none", abr=None)]}
    with pytest.raises(download.ApiError) as excinfo:
        download.pick_audio_format(info_dict, 192)
    assert excinfo.value.status == 404
    assert excinfo.value.code == "no_audio_format"


@pytest.mark.parametrize(
    "target",
    [
        "https://rr1---sn-example.googlevideo.com/videoplayback?x=1",
        "https://cdn.example.com/file.mp4",
    ],
)
def test_validate_redirect_target_accepts_cdn(download, target):
    assert download._validate_redirect_target(target) == target


@pytest.mark.parametrize(
    "target",
    [
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://localhost/file.mp4",
        "ftp://cdn.example.com/file.mp4",
        "not-a-url",
    ],
)
def test_validate_redirect_target_blocks_private(download, target):
    with pytest.raises(download.ApiError) as excinfo:
        download._validate_redirect_target(target)
    assert excinfo.value.code == "bad_redirect"


def test_portrait_effective_height_is_short_side(download, info):
    # A 720x1280 portrait reel counts as 720p, not 1280p.
    reel = _fmt(format_id="reel", width=720, height=1280)
    assert download._effective_height(reel) == 720
    summary = info._format_summary(reel)
    assert summary["height"] == 720
    assert summary["real_height"] == 1280
    assert summary["resolution"] == "720x1280"
    picked = download.pick_video_format({"formats": [reel]}, 720)
    assert picked["format_id"] == "reel"


# ---------------------------------------------------------------------------
# YouTube player-client fallback (bot-block on datacenter IP)
# ---------------------------------------------------------------------------
def test_youtube_fallback_order_and_first_success(shared, monkeypatch):
    calls = []

    def fake_once(url, client=None):
        calls.append(client)
        if client in ("default", "ios_producer"):
            raise Exception("Sign in to confirm you're not a bot")
        return {"id": "ok", "client": client}

    monkeypatch.setattr(shared, "_extract_once", fake_once)
    result = shared._extract(YT_URL)
    assert calls == ["default", "ios_producer", "android_vr"]
    assert result["client"] == "android_vr"


def test_youtube_fallback_all_clients_fail(shared, monkeypatch):
    calls = []

    def fake_once(url, client=None):
        calls.append(client)
        raise Exception("Sign in to confirm you're not a bot")

    monkeypatch.setattr(shared, "_extract_once", fake_once)
    with pytest.raises(Exception, match="not a bot"):
        shared._extract(YT_URL)
    assert calls == list(shared.YOUTUBE_CLIENTS)
    # extract_info maps the final failure to a clean human 503.
    with pytest.raises(shared.ApiError) as excinfo:
        shared.extract_info(YT_URL)
    assert excinfo.value.code == "platform_blocked"
    assert "not a problem with your link" in excinfo.value.message


def test_youtube_fallback_stops_on_terminal_error(shared, monkeypatch):
    calls = []

    def fake_once(url, client=None):
        calls.append(client)
        raise Exception("This is a private video")

    monkeypatch.setattr(shared, "_extract_once", fake_once)
    with pytest.raises(Exception, match="private"):
        shared._extract(YT_URL)
    assert calls == ["default"]  # no budget burned on other clients


def test_non_youtube_single_attempt_no_client(shared, monkeypatch):
    calls = []
    monkeypatch.setattr(
        shared, "_extract_once",
        lambda url, client=None: calls.append(client) or {"id": "ig"})
    assert shared._extract("https://www.instagram.com/reel/abc/") == {"id": "ig"}
    assert calls == [None]


def test_youtube_clients_are_supported_names(shared):
    # yt-dlp 2026.12.12 INNERTUBE_CLIENTS keys (+ the 'default' alias).
    assert shared.YOUTUBE_CLIENTS == (
        "default", "ios_producer", "android_vr", "android",
        "ios", "tv", "mweb", "web_safari",
    )
    assert shared.EXTRACT_TIMEOUT < 30  # inside Vercel maxDuration
    assert shared.YOUTUBE_ATTEMPT_TIMEOUT <= shared.EXTRACT_TIMEOUT


def test_has_usable_format_rejects_storyboards(shared):
    storyboards = {"formats": [
        _fmt(format_id="sb0", ext="mhtml", height=90, width=160,
             vcodec="none", acodec="none"),
        _fmt(format_id="sb1", ext="jpg", height=180, width=320,
             vcodec="none", acodec="none"),
    ]}
    assert shared._has_usable_format(storyboards) is False
    assert shared._has_usable_format({"formats": [_fmt(height=360)]}) is True
    audio = {"formats": [_fmt(ext="m4a", height=None, width=None,
                              vcodec="none", abr=128.0)]}
    assert shared._has_usable_format(audio) is True


def test_map_format_not_available_is_platform_blocked(shared):
    err = shared.map_extract_error(
        Exception("ERROR: Requested format is not available"), YT_URL)
    assert err.code == "platform_blocked"
    assert err.status == 503
