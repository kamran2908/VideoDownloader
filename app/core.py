"""
core.py - the download engine (no GUI code in here).

It drives the yt-dlp program as a separate process. That design means the
yt-dlp engine can be updated on its own (yt-dlp -U) without rebuilding the app,
which matters because YouTube / X change often.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import hashlib
import tempfile
import time
from html.parser import HTMLParser
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlparse

IS_WINDOWS = sys.platform.startswith("win")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # hides the black console box on Windows

try:  # written by the build (GitHub Actions) with the real version number and repository
    import build_info
    APP_VERSION = str(getattr(build_info, "VERSION", "dev"))
    UPDATE_REPO = str(getattr(build_info, "REPO", ""))
except ImportError:
    APP_VERSION, UPDATE_REPO = "dev", ""

PLATFORMS = ["Auto-detect", "YouTube", "Twitter / X", "Instagram", "Facebook", "Other website"]
QUALITIES = ["Best available", "2160p", "1440p", "1080p", "720p", "480p", "360p", "Audio only (MP3)"]
COOKIES_FILE_LABEL = "cookies.txt file..."
BROWSERS = ["None", "firefox", "edge", "chrome", "brave", COOKIES_FILE_LABEL]
_NICE_QUALITY = {"2160p": "2160p (4K)", "1440p": "1440p (2K)"}
MP3_KBPS = 192


def quality_label(key: str) -> str:
    return _NICE_QUALITY.get(key, key)


# ------------------------------------------------------------------ paths

def app_dir() -> Path:
    """Folder the app lives in (works both as a script and as a built .exe)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(name: str) -> Path:
    """Location of a file bundled inside the app (like the icon)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", app_dir())) / name
    return Path(__file__).resolve().parent / name


def data_dir() -> Path:
    """Per-user folder for settings and the updatable copy of yt-dlp."""
    base = (
        os.environ.get("LOCALAPPDATA")
        or os.environ.get("XDG_DATA_HOME")
        or str(Path.home() / ".local" / "share")
    )
    folder = Path(base) / "VideoDownloader"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _exe(name: str) -> str:
    return name + (".exe" if IS_WINDOWS else "")


def bundled_bin_dir() -> Path:
    return app_dir() / "bin"


def ytdlp_command():
    """
    Command (list) used to run yt-dlp, or None if it can't be found.
    On Windows the installer ships yt-dlp.exe; we copy it to the user's data
    folder so it can update itself there without needing admin rights.
    """
    bundled = bundled_bin_dir() / _exe("yt-dlp")
    user_copy = data_dir() / _exe("yt-dlp")

    if bundled.exists():
        if not user_copy.exists():
            try:
                shutil.copy2(bundled, user_copy)
            except OSError:
                return [str(bundled)]
        return [str(user_copy)]

    found = shutil.which("yt-dlp")
    if found:
        return [found]

    if not getattr(sys, "frozen", False):  # developer fallback: pip install yt-dlp
        try:
            import yt_dlp  # noqa: F401
            return [sys.executable, "-m", "yt_dlp"]
        except ImportError:
            pass
    return None


def deno_path():
    """Bundled Deno (JavaScript runtime yt-dlp needs for full YouTube support), or None."""
    p = bundled_bin_dir() / _exe("deno")
    return str(p) if p.exists() else None


def ffmpeg_dir():
    """Folder containing ffmpeg (bundled copy first, then PATH), or None."""
    bundled = bundled_bin_dir()
    if (bundled / _exe("ffmpeg")).exists():
        return str(bundled)
    found = shutil.which("ffmpeg")
    return str(Path(found).parent) if found else None


# ------------------------------------------------------------------ settings

def load_settings() -> dict:
    try:
        return json.loads((data_dir() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(settings: dict) -> None:
    try:
        (data_dir() / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except OSError:
        pass


# ------------------------------------------------------------------ download history

HISTORY_LIMIT = 300
_history_lock = threading.Lock()


def load_history() -> list:
    try:
        data = json.loads((data_dir() / "history.json").read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_history(entries: list) -> None:
    try:
        (data_dir() / "history.json").write_text(
            json.dumps(entries[:HISTORY_LIMIT], indent=2), encoding="utf-8")
    except OSError:
        pass


def add_history(entry: dict) -> None:
    with _history_lock:
        entries = load_history()
        entries.insert(0, entry)
        _write_history(entries)


def clear_history() -> None:
    with _history_lock:
        _write_history([])
    try:                                   # the saved thumbnails go with it
        for f in thumbs_dir().glob("*.jpg"):
            f.unlink()
    except OSError:
        pass


def thumbs_dir() -> Path:
    d = data_dir() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def thumb_path_for(file) -> Path:
    """Where the small picture for one saved file lives (named after the file's path)."""
    import hashlib
    return thumbs_dir() / (hashlib.md5(str(file).encode("utf-8", "replace")).hexdigest() + ".jpg")


def set_history_thumb(file: str, thumb: str) -> None:
    with _history_lock:
        entries = load_history()
        for e in entries:
            if e.get("file") == file:
                e["thumb"] = thumb
        _write_history(entries)


_AUDIO_EXT = {".mp3", ".m4a", ".aac", ".opus", ".ogg", ".wav", ".flac"}


def make_video_thumb(file: str):
    """Cut one frame out of a saved video/GIF as a small JPEG. Returns its path, or None."""
    src = Path(file)
    if src.suffix.lower() in _AUDIO_EXT or not src.exists():
        return None
    ff = ffmpeg_exe()
    if not ff:
        return None
    dest = thumb_path_for(file)
    for start in ("1", "0"):                # a clip shorter than 1 s has no frame at 1 s: retry at the start
        try:
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-ss", start, "-i", str(src), "-frames:v", "1",
                            "-vf", "scale=256:144:force_original_aspect_ratio=increase,crop=256:144",
                            "-y", str(dest)], capture_output=True, timeout=30, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return None
        if dest.exists() and dest.stat().st_size > 0:
            return str(dest)
    return None


# ------------------------------------------------------------------ helpers

def detect_platform(url: str) -> str:
    host = (urlparse(url).netloc or "").lower()
    if "youtube.com" in host or "youtu.be" in host:
        return "YouTube"
    if any(d in host for d in ("twitter.com", "x.com", "t.co")):
        return "Twitter / X"
    if any(d in host for d in ("instagram.com", "instagr.am", "cdninstagram.com")):
        return "Instagram"
    if any(d in host for d in ("facebook.com", "fb.watch", "fb.com", "fb.me")):
        return "Facebook"
    return "Other website"


def extract_urls(text: str) -> list:
    """Pull every http(s) link out of whatever the user pasted."""
    seen, urls = set(), []
    for u in re.findall(r"https?://[^\s]+", text):
        u = u.rstrip(".,;)\"'")
        if u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def clean_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "", name).strip().rstrip(".")


def error_kind(raw: str) -> str:
    """Rough category of a yt-dlp error message."""
    t = raw.lower()
    if any(h in t for h in ("dpapi", "failed to decrypt", "could not copy", "cookie database")) or \
            ("cookie" in t and any(h in t for h in ("decrypt", "database", "unsupported browser", "could not find"))):
        return "cookies"
    if "private video" in t or "private account" in t:
        return "private"
    if "drm" in t:
        return "drm"
    if "ffmpeg" in t or "ffprobe" in t or "postprocess" in t:
        return "ffmpeg"
    if any(h in t for h in ("not a bot", "sign in", "log in", "login", "authentication", "use --cookies",
                            "nsfw", "age-restricted", "age restricted", "confirm your age",
                            "age verification", "protected account", "protected tweet", "tweet is protected",
                            "members-only", "members only")):
        return "login"
    if any(h in t for h in ("geo restrict", "geo-restrict", "geo bypass", "your country", "geographic")):
        return "geo"
    if "no video could be found" in t or "no video formats found" in t:
        return "novideo"
    if any(h in t for h in ("unavailable", "removed", "deleted", "does not exist", "404", "suspended",
                            "not found")):
        return "gone"
    if "unsupported url" in t:
        return "unsupported"
    if "429" in t or "rate limit" in t or "too many requests" in t:
        return "ratelimit"
    if "403" in t or "forbidden" in t:
        return "403"
    if "requested format" in t:
        return "format"
    if "unable to download" in t or "getaddrinfo" in t or "timed out" in t or "connection" in t \
            or "network is unreachable" in t:
        return "network"
    return "other"


# Options the app uses itself; they are not yt-dlp settings and must never reach build_args()
_APP_ONLY_OPTS = ("mode", "gif_width", "gif_fps", "gif_start", "gif_end", "gif_original", "mp4")

# Errors where trying a different way to download can help. The rest (login, private, removed...) can't be fixed by retrying.
RETRYABLE_KINDS = {"403", "format", "ffmpeg", "other", "network"}
# Problems that are often temporary (a hiccup, or the site saying "slow down"): after trying every way once,
# the app waits a few seconds and runs the whole list once more before it shows Failed.
TRANSIENT_KINDS = {"network", "ratelimit", "other", "403"}

_MESSAGES = {
    "cookies": ("Couldn't read your browser login. Close the browser and try again, or try Firefox. "
                "You can also pick “cookies.txt file...” under Browser login."),
    "login": ("This needs you to be signed in (for example an age-restricted or sensitive post). "
              "Sign in to the site in Firefox, then choose Firefox under Browser login and press Retry. "
              "Or choose “cookies.txt file...”."),
    "private": "This video is private, so it can't be downloaded.",
    "geo": "This video is blocked in your country.",
    "novideo": ("No downloadable video was found at this link. If the video is inside a quoted post or a reply, "
                "paste the link of that post itself. Some posts need a sign-in (see Browser login)."),
    "gone": "This video isn't available. It may have been removed, made private, or the account is gone.",
    "unsupported": "This link isn't supported. Make sure it's a link to a video page.",
    "drm": "This video is protected (DRM) and can't be saved.",
    "ratelimit": "The site is limiting requests right now. Wait a few minutes and try again.",
    "403": "The site refused the download (error 403). Press “Update downloader” and try again.",
    "format": "The site doesn't offer a format this app can save for this video.",
    "network": "Couldn't reach the site. Check your internet connection and try again.",
    "ffmpeg": "A required component (ffmpeg) failed. Try again, or reinstall the app.",
}


def friendly_error(raw: str) -> str:
    """Turn yt-dlp's technical errors into plain advice."""
    kind = error_kind(raw)
    if kind in _MESSAGES:
        return _MESSAGES[kind]
    short = " ".join(raw.split())
    short = re.sub(r";? ?please report this issue.*$", "", short, flags=re.I)
    return "The download failed: " + (short[:200] + ("…" if len(short) > 200 else ""))


# ------------------------------------------------------------------ link preview

def _cookie_args(browser: str) -> list:
    """'firefox' -> --cookies-from-browser firefox;  'file:C:\\x\\cookies.txt' -> --cookies <file>."""
    if not browser or browser == "None":
        return []
    if browser.startswith("file:"):
        return ["--cookies", browser[5:]]
    return ["--cookies-from-browser", browser]


def fetch_info(url: str, browser: str = "") -> dict:
    """
    Look up a link without downloading it. Returns a dict with
    title / uploader / duration / thumbnail / is_playlist / count,
    or {"error": "plain-language message"}.
    """
    try:                                   # Giphy / Tenor / direct .gif links are handled by the app itself
        media = resolve_gif_link(url)
    except Exception:
        media = None
    if media:
        return _info_from_media(media)

    base = ytdlp_command()
    if not base:
        return {"error": "The downloader engine was not found."}

    args = ["--dump-single-json", "--no-warnings", "--skip-download",
            "--no-playlist", "--flat-playlist"]
    deno = deno_path()
    if deno:
        args += ["--js-runtimes", f"deno:{deno}"]
    args += _cookie_args(browser)
    args.append(url)

    try:
        out = subprocess.run(base + args, capture_output=True, text=True, timeout=60,
                             creationflags=NO_WINDOW, env=_env(), stdin=subprocess.DEVNULL,
                             encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"error": "Looking up this link took too long."}
    except (OSError, subprocess.SubprocessError) as e:
        return {"error": f"Could not start the downloader: {e}"}

    if out.returncode != 0:
        errs = [ln for ln in out.stderr.splitlines() if ln.startswith("ERROR")]
        raw = errs[-1][6:].strip() if errs else "Could not read this link."
        if error_kind(raw) == "unsupported":           # maybe a page that simply contains a GIF or a short video
            try:
                media = resolve_gif_link(url, scrape=True)
            except Exception:
                media = None
            if media:
                return _info_from_media(media)
        return {"error": friendly_error(raw)}

    try:
        data = json.loads(out.stdout)
    except ValueError:
        return {"error": "Could not read the video details."}

    thumb = data.get("thumbnail")
    if not thumb and data.get("thumbnails"):
        thumb = data["thumbnails"][-1].get("url")
    entries = data.get("entries") or []
    is_playlist = data.get("_type") == "playlist"
    try:
        if not is_playlist:
            _normalize_formats(data)
            fill_missing_sizes(data)
    except Exception:
        pass                                    # sizes are a nicety: never let them break the preview
    try:
        plans = [] if is_playlist else plan_qualities(data)                         # MP4 choice
        plans_best = [] if is_playlist else plan_qualities(data, compat=False)      # MKV choice (highest quality)
        if any(p.get("size") is None and p.get("fmt") for p in plans):
            write_size_report(data, plans)
    except Exception:
        plans, plans_best = [], []
    heights = [(_num(f.get("height")), _num(f.get("width"))) for f in (data.get("formats") or [])
               if isinstance(f, dict) and _has_video(f)]
    top_h, top_w = max(heights) if heights else (_num(data.get("height")), _num(data.get("width")))
    return {
        "title": data.get("title") or url,
        "uploader": data.get("uploader") or data.get("channel") or "",
        "duration": data.get("duration_string") or "",
        "thumbnail": thumb or "",
        "is_playlist": is_playlist,
        "count": len(entries),
        "plans": plans,
        "plans_best": plans_best,
        "seconds": _num(data.get("duration")) or None,
        "width": int(top_w) or None,
        "height": int(top_h) or None,
        "gif_site": False,
        "gif_original": False,
    }


def fetch_thumbnail(url: str):
    """Download a thumbnail image. Returns bytes, or None if it fails."""
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read(3_000_000)
    except Exception:
        return None


# ------------------------------------------------------------------ quality planning
#
# We choose the exact video + audio streams ourselves (instead of letting yt-dlp's
# default ranking decide) so that:
#   * the size shown to the user is the size of the streams we will really download,
#   * HDR versions (which look washed-out on normal screens) are avoided,
#   * 60 fps is preferred (but never at the cost of compatibility), and
#   * up to 1080p we prefer H.264 + AAC (plays everywhere, saves as .mp4), above that VP9/AV1.

def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _vc(f):
    v = f.get("vcodec")
    return "unknown" if v in (None, "") else str(v).lower()


def _ac(f):
    a = f.get("acodec")
    return "unknown" if a in (None, "") else str(a).lower()


def _has_video(f):
    return _vc(f) != "none" and _num(f.get("height")) > 0


def _has_audio(f):
    return _ac(f) != "none"


def _is_audio_only(f):
    return _vc(f) == "none" and _ac(f) not in ("none", "unknown")


def _family(f):
    v = _vc(f)
    if v.startswith(("avc1", "h264")):
        return "avc"
    if v.startswith(("vp09", "vp9")):
        return "vp9"
    if v.startswith("av01"):
        return "av1"
    if v.startswith(("hev", "hvc", "h265")):
        return "hevc"
    return "other"


def _bucket(f):
    """Quality bucket (the usual '1080p' naming). Uses the short side so vertical videos are named correctly."""
    h, w = _num(f.get("height")), _num(f.get("width"))
    q = min(h, w) if (h and w) else h
    for b in (2160, 1440, 1080, 720, 480, 360, 240, 144):
        if abs(q - b) <= b * 0.08:
            return b
    if h > w > 0:                         # a tall video such as 608x1080: YouTube calls it by its height (1080p)
        for b in (2160, 1440, 1080, 720, 480, 360, 240, 144):
            if abs(h - b) <= b * 0.08:
                return b
    return int(q)


def _normalize_formats(data: dict) -> None:
    """Some sites (Facebook, Instagram) leave out a stream's height; recover it from 'resolution' or the note."""
    for f in data.get("formats") or []:
        if not isinstance(f, dict) or _num(f.get("height")) > 0 or _vc(f) == "none":
            continue
        m = re.search(r"(\d{2,5})\s*[xX]\s*(\d{2,5})", str(f.get("resolution") or ""))
        if m:
            f["width"], f["height"] = int(m.group(1)), int(m.group(2))
            continue
        m = re.search(r"(\d{3,4})\s*p\b", str(f.get("format_note") or f.get("format") or ""), re.I)
        if m:
            f["height"] = int(m.group(1))


_SIZE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _probe_size(f, timeout=6) -> int:
    """Ask the file's own server how big it is (HEAD, or a 1-byte ranged GET). 0 when it will not say."""
    url = f.get("url")
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return 0
    if any(x in url.lower() for x in (".m3u8", ".mpd")) or str(f.get("protocol", "")).startswith(("m3u8", "http_dash")):
        return 0
    headers = _site_headers(url, f)
    notes = []
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        try:
            req = urllib.request.Request(url, method=method, headers={**headers, **extra})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                total = r.headers.get("Content-Range", "")
                if "/" in total and total.rsplit("/", 1)[1].isdigit():
                    f["_size_note"] = f"{method} ok (range)"
                    return int(total.rsplit("/", 1)[1])
                n = r.headers.get("Content-Length", "")
                if n.isdigit() and int(n) > 1:
                    f["_size_note"] = f"{method} ok"
                    return int(n)
                notes.append(f"{method} {r.status}, no length")
        except urllib.error.HTTPError as e:
            notes.append(f"{method} HTTP {e.code}")
        except Exception as e:
            notes.append(f"{method} {type(e).__name__}")
    f["_size_note"] = "; ".join(notes)
    return 0


def _site_headers(url, f=None) -> dict:
    """Headers the video servers of Instagram / Facebook expect (plus whatever yt-dlp said this stream needs)."""
    h = {"User-Agent": _SIZE_UA}
    host = re.sub(r"^https?://([^/]+).*$", r"\1", url.lower())
    if any(x in host for x in ("instagram", "cdninstagram", "fbcdn")):
        h["Referer"] = "https://www.instagram.com/"
    elif "facebook" in host or "fb." in host:
        h["Referer"] = "https://www.facebook.com/"
    h.update({str(k): str(v) for k, v in ((f or {}).get("http_headers") or {}).items()})
    return h


def _probe_url_duration(f, timeout=15):
    """Length in seconds of a stream, read straight from its URL with ffmpeg (None if it cannot be read)."""
    url, ff = f.get("url"), ffmpeg_exe()
    if not ff or not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return None
    h = _site_headers(url, f)
    ua = h.pop("User-Agent", _SIZE_UA)
    hdr = "".join(f"{k}: {v}\r\n" for k, v in h.items())
    cmd = [str(ff), "-hide_banner", "-user_agent", ua] + (["-headers", hdr] if hdr else []) + ["-i", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                           stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
    if not m:
        return None
    d = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return d if d > 0 else None


def write_size_report(data: dict, plans: list) -> None:
    """When some sizes are still unknown, leave a plain-text report of what the site returned (for troubleshooting)."""
    try:
        lines = [f"link: {data.get('webpage_url') or data.get('original_url') or ''}",
                 f"extractor: {data.get('extractor_key') or data.get('extractor') or ''}",
                 f"duration reported by the site: {data.get('duration')}",
                 "streams (id | protocol | ext | size | height | bitrate | filesize | answer from the server | host):"]
        for f in data.get("formats") or []:
            if not isinstance(f, dict):
                continue
            host = re.sub(r"^https?://([^/]+).*$", r"\1", str(f.get("url") or ""))[:50]
            lines.append(" | ".join(str(x) for x in (
                f.get("format_id"), f.get("protocol"), f.get("ext"), f"{f.get('width')}x{f.get('height')}", f.get("height"),
                f.get("tbr"), f.get("filesize") or f.get("filesize_approx"), f.get("_size_note", "-"), host)))
        lines.append("sizes shown: " + ", ".join(f"{p.get('label')}={p.get('size')}" for p in plans))
        (data_dir() / "size-report.txt").write_text("\n".join(lines), encoding="utf-8")
    except Exception:
        pass


def fill_missing_sizes(data: dict, limit: int = 10, wait: float = 9.0) -> None:
    """
    Instagram (and some Facebook) streams come with no size and no bitrate, so nothing could be calculated.
    For those, ask the server for the real size, a few at once, and never for long.
    """
    from concurrent.futures import ThreadPoolExecutor, wait as _wait
    duration = _num(data.get("duration"))
    todo = [f for f in (data.get("formats") or [])
            if isinstance(f, dict) and (_has_video(f) or _is_audio_only(f)) and _size_of(f, duration)[0] is None]
    todo.sort(key=lambda f: _num(f.get("height")), reverse=True)
    todo = todo[:limit]
    if not todo:
        return
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        jobs = {pool.submit(_probe_size, f): f for f in todo}
        done, _ = _wait(jobs, timeout=wait)
        for job in done:
            try:
                n = job.result()
            except Exception:
                n = 0
            if n > 0:
                jobs[job]["filesize"] = n
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    # Still no size, and the site gave no video length either (so bitrate x length is impossible):
    # read the length from the stream itself, then the bitrate-based estimate works.
    if not _num(data.get("duration")):
        # (also gives the preview its length, and lets the MP3 size be worked out)
        cands = todo or [f for f in (data.get("formats") or []) if isinstance(f, dict) and _has_video(f)][:2]
        for f in cands[:2]:
            d = _probe_url_duration(f, timeout=10)
            if d:
                data["duration"] = d
                break


def _size_of(f, duration):
    """(bytes or None, is_estimate) for one stream."""
    for field, approx in (("filesize", False), ("filesize_approx", True)):
        v = _num(f.get(field))
        if v > 0:
            return int(v), approx
    kbps = _num(f.get("tbr")) or _num(f.get("vbr")) or _num(f.get("abr"))
    if kbps > 0 and duration > 0:
        return int(kbps * 1000 / 8 * duration), True
    return None, True


def _is_plain_mp4(f) -> bool:
    """A normal downloadable .mp4 file (no streaming playlist) whose codecs the site does not state, like X's."""
    return (f.get("ext") == "mp4" and _vc(f) == "unknown"
            and not str(f.get("protocol") or "").startswith(("m3u8", "http_dash")))


def _describe_streams(video, audio, bucket, duration) -> dict:
    """What the chosen streams will become: the file type they give, the codecs, and whether MP4 needs a conversion."""
    fam = _family(video)
    vname = {"avc": "H.264", "vp9": "VP9", "av1": "AV1", "hevc": "H.265"}.get(fam, "")
    src = audio if audio else (video if _has_audio(video) else None)
    ac = _ac(src) if src else ""
    aname = "AAC" if ac.startswith("mp4a") else "Opus" if "opus" in ac else "Vorbis" if "vorbis" in ac else ""
    plain = _is_plain_mp4(video)
    mp4_ok = (fam in ("avc", "hevc", "av1") or plain) and aname in ("AAC", "")
    codec = " + ".join(x for x in (vname or ("video" if not plain else "H.264"), aname) if x)
    return {"native": "MP4" if mp4_ok else "MKV", "merged": audio is not None, "codec": codec,
            "convertible": bucket <= 1080 and (not duration or duration <= MP4_MAX_SECONDS)}


def _video_rank(f, bucket, compat=True):
    sdr = f.get("dynamic_range") in (None, "", "SDR")
    smooth = 1 if _num(f.get("fps")) >= 50 else 0
    if bucket <= 1080:
        codec = {"avc": 4, "vp9": 3, "av1": 2, "hevc": 1}.get(_family(f), 0)
        # Up to 1080p, "plays everywhere" beats "smoother": H.264 goes in a normal .mp4 that WhatsApp, phones and
        # TVs all open, while VP9 + Opus can only be saved as .mkv. Many Shorts offer H.264 at 30 fps but VP9 at
        # 60 fps, so without this the 60 fps VP9 copy won and the file came out as .mkv.
        compatible = 1 if (compat and (_family(f) == "avc" or _is_plain_mp4(f))) else 0
    else:
        codec = {"vp9": 4, "av1": 3, "hevc": 2, "avc": 1}.get(_family(f), 0)
        compatible = 0
    # A single file that already contains the sound (e.g. X/Twitter "http-..." files) is the most reliable
    # choice and needs no merging. Unknown audio info counts as "has sound".
    combined = 1 if _ac(f) != "none" else 0
    bitrate = _num(f.get("tbr")) or _num(f.get("vbr"))
    return (1 if sdr else 0, compatible, smooth, combined, codec, bitrate)


def _pick_audio(audios, video):
    if not audios:
        return None
    wants_aac = _family(video) in ("avc", "av1", "hevc")      # keeps the file a normal .mp4

    def rank(a):
        lang = _num(a.get("language_preference"))             # original language first
        aac = 1 if (wants_aac and _ac(a).startswith("mp4a")) else 0
        return (lang, aac, _num(a.get("abr")) or _num(a.get("tbr")))

    return max(audios, key=rank)


def _safe_id(fid):
    return bool(fid) and re.fullmatch(r"[A-Za-z0-9._-]+", str(fid)) is not None


def format_size(n) -> str:
    if not n:
        return "size unknown"
    n = float(n)
    if n < 1024 ** 2:
        return f"~{max(n / 1024, 1):.0f} KB"
    if n < 1024 ** 3:
        mb = n / 1024 ** 2
        return f"~{mb:.0f} MB" if mb >= 100 else f"~{mb:.1f} MB"
    return f"~{n / 1024 ** 3:.2f} GB"


def plan_qualities(data: dict, compat: bool = True) -> list:
    """
    Work out which qualities a video offers, the exact streams for each, and the size.
    Returns [] when the site gives no usable format list (the app then falls back to yt-dlp's own choice).
    """
    formats = [f for f in (data.get("formats") or []) if isinstance(f, dict)]
    duration = _num(data.get("duration"))
    videos = [f for f in formats if _has_video(f)]
    audios = [f for f in formats if _is_audio_only(f)]
    if not videos:
        return []

    groups = {}
    for f in videos:
        groups.setdefault(_bucket(f), []).append(f)

    plans = []
    for bucket in sorted(groups, reverse=True)[:7]:
        best = max(groups[bucket], key=lambda f: _video_rank(f, bucket, compat))
        need_audio = _ac(best) == "none"
        aud = _pick_audio(audios, best) if need_audio else None
        if need_audio and aud is None:        # nothing to pair it with: a silent video is worse than a single file
            with_sound = [f for f in groups[bucket] if _ac(f) != "none"]
            if with_sound:
                best = max(with_sound, key=lambda f: _video_rank(f, bucket, compat))
                need_audio = False

        v_size, v_est = _size_of(best, duration)
        a_size, a_est = _size_of(aud, duration) if aud else (0, False)
        size = (v_size or 0) + (a_size or 0) if v_size else None

        ids = str(best.get("format_id"))
        if aud:
            ids += "+" + str(aud.get("format_id"))
        usable = _safe_id(best.get("format_id")) and (not aud or _safe_id(aud.get("format_id")))

        plans.append({
            "bucket": bucket,
            "name": f"{bucket}p" + (str(int(_num(best.get("fps")))) if _num(best.get("fps")) >= 50 else ""),
            "fmt": ids if usable else None,
            "size": size,
            **_describe_streams(best, aud, bucket, duration),
        })

    out = []
    top = plans[0]
    meta = lambda p: {k: p[k] for k in ("native", "merged", "codec", "convertible")}
    out.append({"key": "Best available", "label": f"Best available ({top['name']})",
                "fmt": top["fmt"], "size": top["size"], **meta(top)})
    for p in plans[1:]:
        out.append({"key": f"{p['bucket']}p", "label": quality_label(f"{p['bucket']}p") if p["name"] == f"{p['bucket']}p" else p["name"],
                    "fmt": p["fmt"], "size": p["size"], **meta(p)})
    if duration > 0:
        out.append({"key": "Audio only (MP3)", "label": "Audio only (MP3)", "fmt": None,
                    "size": int(duration * MP3_KBPS * 1000 / 8)})
    else:
        out.append({"key": "Audio only (MP3)", "label": "Audio only (MP3)", "fmt": None, "size": None})
    return out


# ------------------------------------------------------------------ command building

# Used only when we could not plan the streams ourselves (playlists, or the preview failed).
# (H.264 before fps: same reason as in _video_rank - an .mp4 that plays everywhere beats 60 fps VP9 in an .mkv)
FALLBACK_SORT = "res,vcodec:h264,fps,+hdr,acodec:aac"
# MKV choice: smoothness (60 fps) first, as before
FALLBACK_SORT_BEST = "res,fps,+hdr,vcodec:h264,acodec:aac"


def build_args(url, folder, name="", quality="Best available", playlist=False,
               browser="", ffmpeg_location=None, fmt=None, js_runtime=None,
               sort=True, simple=False, impersonate=False, gif_height=0, out_file=None, container="auto"):
    """
    Everything after the yt-dlp program name.
      fmt         exact streams chosen by the app (falls back to the usual best if they fail)
      sort        use the app's own ranking for the fallback choice
      container   "auto": the video's own type - best quality, .mp4 when the streams are H.264/AAC, else .mkv
                  "mp4":  prefer H.264/AAC so the file is a normal .mp4 (plays everywhere, best for sharing)
                  "mkv":  best quality, always merged into .mkv
      simple      only single-file formats (the most compatible way; used for retries)
      impersonate pretend to be a normal browser (helps with sites that block downloaders)
      gif_height  when making a GIF: fetch only a small picture-only video of at most this height
    """
    args = [
        "--newline", "--progress", "--windows-filenames",
        "--trim-filenames", "150",
        "--progress-template",
        "download:[PROG]%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s",
        "--progress-template", "postprocess:[POST]%(progress.postprocessor)s",
        "--print", "after_move:[FILE]%(filepath)s",
        "--print", "after_move:[RES]%(width)s|%(height)s",
        "-P", str(folder),
    ]
    if out_file:   # the same paths again, written to a file as UTF-8 (the console can garble special characters)
        args += ["--print-to-file", "after_move:%(filepath)s", str(out_file)]

    if ffmpeg_location:
        args += ["--ffmpeg-location", ffmpeg_location]
    if js_runtime:
        args += ["--js-runtimes", f"deno:{js_runtime}"]
    if impersonate:
        args += ["--impersonate", "chrome"]

    # output name (X/Twitter titles are the whole tweet text: keep them short and add the tweet id)
    default_name = ("%(title).90s [%(id)s]" if detect_platform(url) in ("Twitter / X", "Instagram", "Facebook")
                    else "%(title)s")
    if playlist:
        args += ["--yes-playlist", "-o",
                 "%(playlist_title|Videos)s/%(playlist_index&{} - |)s%(title)s.%(ext)s"]
    else:
        safe = clean_filename(name).replace("%", "%%")
        args += ["--no-playlist", "-o", (safe if safe else default_name) + ".%(ext)s"]

    # quality
    m = re.match(r"(\d+)p", quality)
    cap = m.group(1) if m else None
    if quality.startswith("Audio"):
        args += ["-f", "b" if simple else "bestaudio/best", "-x", "--audio-format", "mp3",
                 "--audio-quality", f"{MP3_KBPS}K"]
    elif gif_height and not simple:
        args += ["-f", f"bv*[height<={gif_height}]/b[height<={gif_height}]/bv*/b", "-S", FALLBACK_SORT]
    elif simple or not ffmpeg_location:
        args += ["-f", (f"b[height<={cap}]/b" if cap else "b") + "/best"]
    else:
        fallback = f"bv*[height<={cap}]+ba/b[height<={cap}]/b" if cap else "bv*+ba/b"
        chosen = f"{fmt}/{fallback}" if fmt else fallback
        args += ["-f", chosen]
        if sort:
            args += ["-S", FALLBACK_SORT if container == "mp4" else FALLBACK_SORT_BEST]
        # auto / mp4: an .mp4 when the streams allow it (H.264/AAC), otherwise .mkv (VP9/Opus keep full quality;
        # with the MP4 choice the app then converts it afterwards). mkv: always .mkv.
        args += ["--merge-output-format", "mkv" if container == "mkv" else "mp4/mkv"]

    args += _cookie_args(browser)
    args.append(url)
    return args


# ------------------------------------------------------------------ running yt-dlp

def _env():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def kill_tree(pid: int) -> None:
    """Stop yt-dlp AND any child process it started."""
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def get_version() -> str:
    cmd = ytdlp_command()
    if not cmd:
        return "not found"
    try:
        out = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=60,
                             creationflags=NO_WINDOW, env=_env(), stdin=subprocess.DEVNULL)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def update_ytdlp() -> str:
    """Ask yt-dlp to update itself. Returns a short human message."""
    cmd = ytdlp_command()
    if not cmd:
        return "Downloader engine not found."
    try:
        out = subprocess.run(cmd + ["-U"], capture_output=True, text=True, timeout=120,
                             creationflags=NO_WINDOW, env=_env(), stdin=subprocess.DEVNULL,
                             encoding="utf-8", errors="replace")
        text = (out.stdout + "\n" + out.stderr).strip()
        low = text.lower()
        if "unable to obtain version info" in low or "error" in low:
            return "Couldn't check for updates right now (are you offline?). You can still download."
        if "up to date" in low:
            return "Downloader is up to date."
        if "updated yt-dlp" in low or "updating to" in low:
            return "Downloader updated to the latest version."
        return text.splitlines()[-1] if text else "Update check finished."
    except subprocess.TimeoutExpired:
        return "Update check timed out (are you offline?)."
    except (OSError, subprocess.SubprocessError) as e:
        return f"Update check failed: {e}"


def _move_out_of_temp(files, tmp_dir: Path, final_folder: Path) -> list:
    """Move finished files from the temp folder into the real folder (never overwriting)."""
    moved = []
    for f in files:
        src = Path(f)
        try:
            rel = src.relative_to(tmp_dir)
        except ValueError:
            rel = Path(src.name)
        dest = final_folder / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        n = 1
        while dest.exists():
            dest = dest.with_name(f"{rel.stem} ({n}){rel.suffix}")
            n += 1
        try:
            shutil.move(str(src), str(dest))
            moved.append(str(dest))
        except OSError:
            moved.append(str(src))
    return moved


# ------------------------------------------------------------------ app updates (GitHub Releases)

UPDATE_API = "https://api.github.com/repos/{repo}/releases/latest"
UPDATE_DOWNLOAD_PREFIX = "https://github.com/{repo}/releases/download/"
SETUP_NAME = "VideoDownloader-Setup.exe"


class UpdateError(Exception):
    pass


def parse_version(text) -> tuple:
    """'v1.2.3' -> (1, 2, 3). Returns () when there are no digits (e.g. 'dev')."""
    return tuple(int(n) for n in re.findall(r"\d+", str(text).split("-")[0]))


def _http_get(url, timeout=20, limit=2_000_000) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "VideoDownloader-updater",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(limit)


def check_for_update_detail():
    """
    Ask GitHub for the newest release.
    Returns (info, problem):
      info    a dict describing the release when it is newer than this app, otherwise None
      problem a plain-words reason when the check could not be completed ("" when it worked)
    """
    if not UPDATE_REPO:
        return None, "Update checks are switched off in this copy (it is running from the source code)."
    try:
        data = json.loads(_http_get(UPDATE_API.format(repo=UPDATE_REPO)).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, "GitHub has no public release to check yet. (The repository must be public and have a release.)"
        if e.code in (403, 429):
            return None, "GitHub is limiting requests right now. Please try again in a few minutes."
        return None, f"GitHub answered with an error ({e.code}). Please try again later."
    except Exception:
        return None, "Couldn't reach GitHub. Check your internet connection and try again."
    latest, current = parse_version(data.get("tag_name", "")), parse_version(APP_VERSION)
    if not latest or not current or latest <= current:
        return None, ""
    assets = {a.get("name"): a for a in (data.get("assets") or []) if isinstance(a, dict)}
    setup = assets.get(SETUP_NAME)
    if not setup or not setup.get("browser_download_url"):
        return None, f"Version {str(data.get('tag_name', '')).lstrip('vV')} exists but its installer isn't attached yet. Try again later."
    sha = assets.get(SETUP_NAME + ".sha256") or {}
    return {
        "version": str(data.get("tag_name", "")).lstrip("vV"),
        "url": setup["browser_download_url"],
        "size": setup.get("size") or 0,
        "sha_url": sha.get("browser_download_url", ""),
        "digest": setup.get("digest") or "",
        "notes": str(data.get("body") or "")[:600],
        "page": data.get("html_url") or "",
    }, ""


def check_for_update():
    """The quiet version used at start-up: the release dict if there is a newer one, otherwise None."""
    return check_for_update_detail()[0]


def download_update(info, on_progress=None, should_cancel=None) -> str:
    """Download the new installer to a temp folder and check its checksum. Returns the file path."""
    url = info["url"]
    if not url.startswith(UPDATE_DOWNLOAD_PREFIX.format(repo=UPDATE_REPO)):
        raise UpdateError("The update address looks wrong, so nothing was downloaded.")

    expected = None
    if info.get("sha_url"):
        try:
            m = re.search(r"\b[0-9a-fA-F]{64}\b", _http_get(info["sha_url"]).decode("ascii", "replace"))
            expected = m.group(0).lower() if m else None
        except Exception:
            expected = None
    if not expected and str(info.get("digest", "")).startswith("sha256:"):
        expected = info["digest"][7:].strip().lower()

    folder = Path(tempfile.gettempdir()) / "VideoDownloader-update"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / SETUP_NAME
    digest = hashlib.sha256()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "VideoDownloader-updater"})
        with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or info.get("size") or 0)
            done = 0
            while True:
                if should_cancel and should_cancel():
                    raise UpdateError("Update cancelled.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if on_progress:
                    on_progress(done, total)
    except UpdateError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError(f"The download failed: {e}")

    if expected and digest.hexdigest().lower() != expected:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError("The downloaded file did not match its checksum, so it was not installed.")
    return str(dest)


def launch_installer(path: str) -> None:
    """Start the installer quietly in the background. The caller must close the app right after."""
    if not IS_WINDOWS:
        raise UpdateError("Automatic install only works on Windows.")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ GIFs
#
# "GIF" means two things here:
#   * saving a GIF someone else made (Giphy, Tenor, a direct .gif link, X/Reddit/Imgur "GIFs" ...)
#   * turning a piece of any video into a GIF (pick From / To, up to 30 seconds)

GIF_MAX_SECONDS = 30
GIF_PRESETS = {"Small": (320, 10), "Medium": (480, 15), "Large": (640, 20)}   # name -> (width in px, frames per second)
GIF_ORIGINAL_LABEL = "Original GIF (as the site has it)"
_GIF_BYTES_PER_PIXEL = 0.35            # rough average, only used for the size guess
_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_GIF_HOSTS = ("tenor.com", "giphy.com")


def gif_preset_label(name: str) -> str:
    w, fps = GIF_PRESETS[name]
    return f"{name}  ·  {w} px  ·  {fps} fps"


def parse_time(text):
    """'90' -> 90.0, '1:30' -> 90.0, '01:02:03.5' -> 3723.5, '' -> None. Raises ValueError for junk."""
    t = (text or "").strip().replace(",", ".")
    if not t:
        return None
    parts = t.split(":")
    if len(parts) > 3 or any(p.strip() == "" for p in parts):
        raise ValueError(text)
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)       # float() raises ValueError for junk
    if total < 0:
        raise ValueError(text)
    return total


def format_time(seconds) -> str:
    seconds = max(0, int(round(seconds or 0)))
    h, rem = divmod(seconds, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def estimate_gif_bytes(width, fps, seconds, aspect=0.5625) -> int:
    """A rough guess: GIF sizes vary a lot with the picture (flat animation is small, film is big)."""
    return int(width * (width * aspect) * fps * seconds * _GIF_BYTES_PER_PIXEL)


def gif_length(start, end, duration):
    """Seconds of video that will go into the GIF -> (length, '') or (None, 'message for the user')."""
    s = start or 0.0
    if duration and s >= duration:
        return None, f"The start time is after the end of the video (it is {format_time(duration)} long)."
    if end is not None:
        length = end - s
    elif start is not None:
        length = min((duration - s) if duration else GIF_MAX_SECONDS, GIF_MAX_SECONDS)
    elif duration:
        if duration > GIF_MAX_SECONDS + 0.5:
            return None, (f"This video is {format_time(duration)} long. Set From and To to choose up to "
                          f"{GIF_MAX_SECONDS} seconds.")
        length = duration
    else:
        length = GIF_MAX_SECONDS            # length unknown: never make more than the limit
    if duration and end is not None:
        length = min(length, duration - s)  # an end time past the end of the video just means "until the end"
    if length <= 0:
        return None, "The end time must be after the start time."
    if length > GIF_MAX_SECONDS + 0.01:
        return None, f"A GIF can be at most {GIF_MAX_SECONDS} seconds long."
    return length, ""


def build_gif_command(ffmpeg, src, out, start=None, length=None, width=480, fps=15) -> list:
    """ffmpeg command for a good-looking GIF (its own 256-colour palette per clip, no upscaling)."""
    vf = (f"fps={int(fps)},scale='min({int(width)},iw)':-2:flags=lanczos,split[a][b];"
          "[a]palettegen=stats_mode=diff[p];"
          "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle")
    cmd = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
           "-progress", "pipe:1", "-nostats"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if length:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-vf", vf, "-an", "-loop", "0", str(out)]
    return cmd


# ---- an MP4 that WhatsApp, phones and TVs all open ------------------------------------------------------
# YouTube often has a video only as VP9 + Opus, which can only be saved as .mkv/.webm. WhatsApp cannot read the
# picture size inside those files, so it shows them small with black bars. We then re-save the video as H.264 + AAC.
# The bundled ffmpeg is the free LGPL build: it has no software x264, so we use whatever H.264 encoder it does have
# (on Windows normally Media Foundation, or the graphics card's encoder).

_H264_ENCODERS = ("libx264", "h264_mf", "h264_nvenc", "h264_qsv", "h264_amf")
MP4_MAX_SECONDS = 20 * 60            # longer clips are left alone: re-encoding them could take very long
MP4_MAX_SIDE = 1920                  # ... and so are anything above 1080p (the long side, 1920 px)


def h264_encoders(ffmpeg) -> list:
    """The H.264 encoders this ffmpeg can use, best first."""
    try:
        r = subprocess.run([str(ffmpeg), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30,
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    names = set(re.findall(r"^\s*V\S*\s+(\S+)", r.stdout or "", re.M))
    return [e for e in _H264_ENCODERS if e in names]


def build_mp4_command(ffmpeg, src, out, encoder, width=0, height=0, fps=30.0) -> list:
    cmd = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats",
           "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    if encoder == "libx264":
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
    else:                                  # hardware / Media Foundation encoders want a bitrate
        kbps = int(min(16000, max(1500, (width or 1080) * (height or 1920) * (fps or 30) * 0.12 / 1000)))
        cmd += ["-c:v", encoder, "-b:v", f"{kbps}k"]
    cmd += ["-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    return cmd


def ffmpeg_exe():
    d = ffmpeg_dir()
    if d:
        p = Path(d) / _exe("ffmpeg")
        if p.exists():
            return str(p)
    return shutil.which("ffmpeg")


def _unique_path(path: Path) -> Path:
    n, cand = 1, path
    while cand.exists():
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return cand


# ---- finding the GIF / video file behind a Giphy, Tenor or similar link ------------------------------

class _MetaParser(HTMLParser):
    """Collects <meta property/name=... content=...> tags."""

    def __init__(self):
        super().__init__()
        self.meta = {}

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        key = (a.get("property") or a.get("name") or "").lower()
        if key and a.get("content"):
            self.meta.setdefault(key, []).append(a["content"].strip())


def _is_http(u) -> bool:
    return isinstance(u, str) and u.lower().startswith(("http://", "https://"))


def scrape_media(html: str) -> dict:
    """Pull the GIF / video addresses out of a page's meta tags (og:image, og:video, twitter:player:stream ...)."""
    parser = _MetaParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    meta = parser.meta

    def urls(*keys):
        for k in keys:
            for v in meta.get(k, []):
                if _is_http(v):
                    yield v

    gif = next((u for u in urls("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src")
                if urlparse(u).path.lower().endswith(".gif")), None)
    videos = list(urls("twitter:player:stream", "og:video:secure_url", "og:video", "og:video:url"))
    video = (next((u for u in videos if urlparse(u).path.lower().endswith(".mp4")), None)
             or next((u for u in videos if urlparse(u).path.lower().endswith(".webm")), None)
             or (videos[0] if videos else None))
    if not (gif or video):
        return {}

    def num(*keys):
        for k in keys:
            for v in meta.get(k, []):
                if v.isdigit():
                    return int(v)
        return None

    title = next(iter(meta.get("og:title", []) + meta.get("twitter:title", [])), "")
    title = re.split(r"\s+GIF\b|\s*[-–|]\s*(?:Tenor|GIPHY)\b", title, maxsplit=1, flags=re.I)[0].strip() or title
    return {"gif": gif, "video": video, "title": title,
            "width": num("og:image:width", "og:video:width"), "height": num("og:image:height", "og:video:height")}


def _fetch_html(url: str, limit=2_500_000) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read(limit)
        charset = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, "replace")


def _giphy_title(slug: str, gif_id: str) -> str:
    words = slug[: -len(gif_id)].strip("-").replace("-", " ").strip() if slug.endswith(gif_id) else slug
    return words.title() or "Giphy GIF"


def resolve_gif_link(url: str, scrape: bool = False):
    """
    For links the download engine can't read but that are really a GIF (or a tiny looping video):
    Giphy and Tenor pages, direct .gif files. Returns {"gif", "video", "title", ...} or None.
    scrape=True also reads any page's meta tags as a last resort.
    """
    p = urlparse(url)
    host = (p.netloc or "").lower().split(":")[0]
    path = p.path or ""
    stem = Path(path).stem or "gif"

    # a direct .gif file
    if path.lower().endswith(".gif"):
        video = None
        if host.endswith("giphy.com"):
            m = re.match(r"^/media/(.+)/giphy\.gif$", path, re.I)
            if m:
                video = p._replace(path=f"/media/{m.group(1)}/giphy.mp4", query="").geturl()
            m = re.match(r"^/([A-Za-z0-9]{6,30})\.gif$", path) if host == "i.giphy.com" else None
            if m:
                video = f"https://media.giphy.com/media/{m.group(1)}/giphy.mp4"
        return {"gif": url, "video": video, "title": stem, "site": host}

    # a Giphy page
    if host == "giphy.com" or host.endswith(".giphy.com"):
        m = re.match(r"^/(?:gifs|stickers|embed|gif)/(?:[^/]*-)?([A-Za-z0-9]{6,30})/?$", path)
        if m:
            gid = m.group(1)
            base = f"https://media.giphy.com/media/{gid}/giphy"
            return {"gif": base + ".gif", "video": base + ".mp4", "site": "Giphy",
                    "title": _giphy_title(path.strip("/").split("/")[-1], gid)}

    if scrape or host in _GIF_HOSTS or host.endswith(".tenor.com") or host.endswith(".giphy.com"):
        if p.scheme in ("http", "https"):
            media = scrape_media(_fetch_html(url))
            if media:
                media["site"] = host
                return media
    return None


def _head_size(url: str):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": _BROWSER_UA})
        with urllib.request.urlopen(req, timeout=8) as resp:
            n = int(resp.headers.get("Content-Length") or 0)
            return n or None
    except Exception:
        return None


def _info_from_media(media: dict) -> dict:
    return {
        "title": media.get("title") or "GIF",
        "uploader": str(media.get("site") or "").replace("www.", ""),
        "duration": "",
        "thumbnail": media.get("gif") or "",
        "is_playlist": False,
        "count": 0,
        "plans": [],
        "seconds": None,
        "width": media.get("width"),
        "height": media.get("height"),
        "gif_site": True,
        "gif_original": bool(media.get("gif")),
        "gif_bytes": _head_size(media["gif"]) if media.get("gif") else None,
        "video_bytes": _head_size(media["video"]) if media.get("video") else None,
    }


def existing_outputs(files, folder, since, recursive=False) -> list:
    """
    The files a download really produced. Printed paths are trusted only if they exist; if none do
    (for example because special characters in the name got garbled on the way), fall back to whatever
    new, finished file appeared in the folder since the download started.
    """
    ok = [str(f) for f in files if f and Path(f).exists()]
    if ok:
        return ok
    found = []
    try:
        for p in (Path(folder).rglob("*") if recursive else Path(folder).glob("*")):
            if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".temp", ".txt") \
                    and not p.name.startswith(".vd_") and p.stat().st_mtime >= since:
                found.append(p)
    except OSError:
        pass
    found.sort(key=lambda q: q.stat().st_mtime)
    if not recursive and found:
        found = found[-1:]                      # one video was downloaded: the newest file is it
    return [str(q) for q in found]


class Result:
    def __init__(self):
        self.ok = False
        self.cancelled = False
        self.files = []
        self.error = ""          # plain-language message
        self.raw = ""            # yt-dlp's own message (for "Copy error")
        self.kind = ""           # category, see error_kind()
        self.log = []            # last lines of yt-dlp output, all attempts
        self.attempts = 0
        self.resolution = ""     # e.g. "1280x720"


class Job:
    """One running download. Create it, call run(), and call cancel() from another thread."""

    def __init__(self):
        self.proc = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            kill_tree(self.proc.pid)

    # ---- one attempt -------------------------------------------------
    def _run_once(self, base, url, opts, variant, on_progress, on_status) -> Result:
        res = Result()

        # Audio extraction deletes its source file afterwards. Work inside a private temp
        # folder so a video you already saved with the same name can never be touched.
        final_folder = Path(opts["folder"])
        tmp_dir = None
        run_opts = {k: v for k, v in opts.items() if k not in _APP_ONLY_OPTS}
        started = time.time() - 2
        paths_file = data_dir() / f"paths_{uuid.uuid4().hex[:8]}.txt"
        run_opts["out_file"] = str(paths_file)
        if opts.get("quality", "").startswith("Audio"):
            tmp_dir = final_folder / (".vd_tmp_" + uuid.uuid4().hex[:8])
            run_opts["folder"] = str(tmp_dir)
        run_opts.update({k: v for k, v in variant.items() if k not in ("label", "only_if")})

        args = build_args(url, ffmpeg_location=ffmpeg_dir(), js_runtime=deno_path(), **run_opts)
        errors = []
        try:
            self.proc = subprocess.Popen(
                base + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                env=_env(), creationflags=NO_WINDOW,
            )
            part, last_pct = 1, -1.0
            for raw in self.proc.stdout:
                line = raw.strip()
                if line.startswith("[PROG]"):
                    parts = line[6:].split("|")
                    try:
                        pct = float(parts[0].strip().rstrip("%"))
                    except ValueError:
                        pct = None
                    speed = parts[1].strip() if len(parts) > 1 else ""
                    eta = parts[2].strip() if len(parts) > 2 else ""
                    if pct is not None:
                        if pct + 30 < last_pct:      # progress restarted: next stream (e.g. audio)
                            part += 1
                        last_pct = pct
                        if on_progress:
                            on_progress(pct, speed, eta, part)
                    continue
                if line.startswith("[POST]"):
                    if on_status:
                        on_status("Processing file...")
                elif line.startswith("[FILE]"):
                    res.files.append(line[6:])
                elif line.startswith("[RES]"):
                    w, _, h = line[5:].partition("|")
                    if w.strip().isdigit() and h.strip().isdigit():
                        res.resolution = f"{w.strip()}x{h.strip()}"
                elif line:
                    res.log.append(line[:300])
                    if line.startswith("ERROR:"):
                        errors.append(line[6:].strip())
                    elif line.startswith("yt-dlp: error:"):
                        errors.append(line[14:].strip())
                    elif re.match(r"^yt_dlp\.utils\.\w+: ", line):
                        errors.append(line.split(": ", 1)[1].strip())
            code = self.proc.wait()
        except OSError as e:
            res.raw = res.error = f"Could not start the downloader: {e}"
            res.kind = "other"
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            return res

        try:                                   # prefer the exact paths yt-dlp wrote to the file
            written = [ln.strip() for ln in paths_file.read_text(encoding="utf-8", errors="replace").splitlines()
                       if ln.strip()]
            if written:
                res.files = written
        except OSError:
            pass
        finally:
            paths_file.unlink(missing_ok=True)
        if code == 0 and not self.cancelled:
            res.files = existing_outputs(res.files, run_opts["folder"], started, bool(run_opts.get("playlist")))

        if tmp_dir:
            if code == 0 and not self.cancelled:
                res.files = _move_out_of_temp(res.files, tmp_dir, final_folder)
            shutil.rmtree(tmp_dir, ignore_errors=True)

        res.log = res.log[-40:]
        res.cancelled = self.cancelled
        res.ok = (code == 0) and not self.cancelled
        if not res.ok and not res.cancelled:
            last_line = res.log[-1] if res.log else ""
            res.raw = errors[-1] if errors else (last_line or f"The downloader stopped unexpectedly (code {code}).")
            res.kind = error_kind(res.raw)
            res.error = friendly_error(res.raw)
        return res

    # ---- the ways we try, in order ------------------------------------
    @staticmethod
    def _variants(opts):
        steps = [{"label": "as chosen"}]
        if opts.get("quality", "").startswith("Audio"):
            steps.append({"label": "audio from the whole file", "fmt": None, "simple": True})
        else:
            steps.append({"label": "yt-dlp's own pick", "fmt": None, "sort": False})
            steps.append({"label": "single file", "fmt": None, "simple": True})
            steps.append({"label": "browser impersonation", "fmt": None, "simple": True, "impersonate": True,
                          "only_if": ("403", "forbidden", "cloudflare", "impersonat")})
        return steps

    def _download_with_retries(self, base, url, opts, on_progress=None, on_status=None) -> Result:
        res = self._try_every_way(base, url, opts, on_progress, on_status)
        if res.ok or res.cancelled or self.cancelled or res.kind not in TRANSIENT_KINDS:
            return res
        pause = 8.0 if res.kind == "ratelimit" else 3.0
        if on_status:
            on_status("The site didn't answer. Trying again in a few seconds...")
        end = time.time() + pause
        while time.time() < end and not self.cancelled:
            time.sleep(0.2)
        if self.cancelled:
            return res
        again = self._try_every_way(base, url, opts, on_progress, on_status)
        again.attempts = (again.attempts or 0) + (res.attempts or 0)
        again.log = (res.log + ["--- waited, then tried everything again ---"] + again.log)[-80:]
        return again

    def _try_every_way(self, base, url, opts, on_progress=None, on_status=None) -> Result:
        if self.cancelled:
            res = Result()
            res.cancelled = True
            return res
        log, seen_errors, last, previous, tried = [], "", None, None, 0
        for variant in self._variants(opts):
            if self.cancelled:
                break
            only_if = variant.get("only_if")
            if only_if and not any(h in seen_errors.lower() for h in only_if):
                continue
            if tried and on_status:
                on_status("Trying another way...")
            tried += 1
            last = self._run_once(base, url, opts, variant, on_progress, on_status)
            log += [f"--- attempt {tried}: {variant['label']} ---"] + last.log
            if last.ok or last.cancelled:
                break
            if variant.get("impersonate") and "impersonat" in last.raw.lower():
                last = previous             # this build of yt-dlp can't impersonate: keep the real error
                break
            seen_errors += " " + last.raw
            previous = last
            if last.kind not in RETRYABLE_KINDS:
                break                       # login / private / removed ... retrying can't help

        if last is None:                    # cancelled before the first attempt
            last = Result()
            last.cancelled = True
        last.log = log[-80:]
        last.attempts = tried
        last.cancelled = last.cancelled or self.cancelled
        return last

    # ================================================================ GIFs
    def run(self, url, opts, on_progress=None, on_status=None) -> Result:
        """Download (or make a GIF from) one link, trying other ways if the first one fails."""
        if self.cancelled:
            res = Result()
            res.cancelled = True
            return res
        base = ytdlp_command()
        try:
            media = resolve_gif_link(url)           # Giphy / Tenor / direct .gif: the app handles these itself
        except Exception:
            media = None
        if media:
            return self._run_media(media, opts, on_progress, on_status)
        if not base:
            res = Result()
            res.raw = res.error = "The downloader engine (yt-dlp) was not found. Please reinstall the app."
            res.kind = "other"
            return res

        if opts.get("mode") == "gif":
            res = self._run_gif(base, url, opts, on_progress, on_status)
        else:
            res = self._download_with_retries(base, url, opts, on_progress, on_status)
            if (res.ok and not res.cancelled and opts.get("mp4", False)
                    and not str(opts.get("quality", "")).startswith("Audio")):
                try:
                    self._make_mp4(res, on_status)
                except Exception:
                    pass                                # never lose a finished download because of the extra step
        if not res.ok and not res.cancelled and res.kind == "unsupported":
            try:                                    # maybe the page simply contains a GIF or a short video
                media = resolve_gif_link(url, scrape=True)
            except Exception:
                media = None
            if media:
                return self._run_media(media, opts, on_progress, on_status)
        return res

    # ---- .mkv / .webm (VP9 + Opus) -> .mp4 (H.264 + AAC) so WhatsApp and phones can play it properly
    def _make_mp4(self, res, on_status=None):
        ffmpeg = ffmpeg_exe()
        if not ffmpeg or not res.files:
            return
        encoders = h264_encoders(ffmpeg)
        if not encoders:
            return
        new_files = []
        for f in res.files:
            src = Path(f)
            if self.cancelled or src.suffix.lower() not in (".mkv", ".webm") or not src.exists():
                new_files.append(f)
                continue
            dur, w, h = self._probe(ffmpeg, src)
            if not dur or dur > MP4_MAX_SECONDS or (w and h and max(w, h) > MP4_MAX_SIDE):
                new_files.append(f)
                continue
            out = _unique_path(src.with_suffix(".mp4"))
            done = False
            for enc in encoders:
                if self.cancelled:
                    break
                if on_status:
                    on_status("Making an MP4 for WhatsApp...", 0.0)
                cmd = build_mp4_command(ffmpeg, src, out, enc, w or 0, h or 0)
                try:
                    self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                 stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                                 errors="replace", creationflags=NO_WINDOW)
                    for raw in self.proc.stdout:
                        line = raw.strip()
                        if line.startswith(("out_time_us=", "out_time_ms=")) and on_status:
                            try:
                                t = int(line.split("=", 1)[1]) / 1_000_000
                            except ValueError:
                                continue
                            on_status("Making an MP4 for WhatsApp...", min(99.0, t / dur * 100))
                    code = self.proc.wait()
                except OSError:
                    code = -1
                if self.cancelled:
                    break
                ok = code == 0 and out.exists() and out.stat().st_size > 0
                if ok:                                  # the result must be about as long as the original
                    new_dur = self._probe(ffmpeg, out)[0]
                    ok = bool(new_dur) and abs(new_dur - dur) <= max(2.0, dur * 0.03)
                if ok:
                    done = True
                    break
                out.unlink(missing_ok=True)             # this encoder did not work here: try the next one
            if done:
                try:
                    src.unlink()
                except OSError:
                    pass
                new_files.append(str(out))
            else:
                out.unlink(missing_ok=True)
                new_files.append(f)                     # keep the original .mkv: a working file beats none
        res.files = new_files

    # ---- a video from any site (via yt-dlp) -> GIF
    def _run_gif(self, base, url, opts, on_progress, on_status) -> Result:
        folder = Path(opts["folder"])
        width = int(opts.get("gif_width") or 480)
        height_cap = 720 if width > 480 else 480
        tmp = folder / (".vd_gif_" + uuid.uuid4().hex[:8])
        dl = {k: v for k, v in opts.items() if not k.startswith("gif_") and k != "mode"}
        dl.update(folder=str(tmp), name="", playlist=False, fmt=None,
                  quality=f"{height_cap}p", gif_height=height_cap)
        res = self._download_with_retries(base, url, dl, on_progress, on_status)
        try:
            if not res.ok or not res.files:
                if res.ok:
                    res.ok, res.error = False, "Nothing was downloaded."
                return res
            src = Path(res.files[-1])
            if not src.exists():
                left = [q for q in tmp.glob("*") if q.is_file() and q.suffix.lower() not in (".part", ".ytdl")]
                if left:
                    src = max(left, key=lambda q: q.stat().st_size)
            stem = clean_filename(opts.get("name") or "") or src.stem
            return self._finish_gif(src, folder, stem, opts, res, on_status)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _finish_gif(self, src, folder, stem, opts, res, on_status) -> Result:
        """Cut + convert the downloaded file into folder/<stem>.gif. Fills in res."""
        def fail(msg, kind="ffmpeg"):
            res.ok, res.files, res.error, res.raw, res.kind = False, [], msg, msg, kind
            return res

        ffmpeg = ffmpeg_exe()
        if not ffmpeg:
            return fail("ffmpeg was not found, so a GIF can't be made. Please reinstall the app.")
        duration, sw, sh = self._probe(ffmpeg, src)
        start, end = opts.get("gif_start"), opts.get("gif_end")
        length, problem = gif_length(start, end, duration)
        if problem:
            return fail(problem, "other")
        width = int(opts.get("gif_width") or 480)
        fps = int(opts.get("gif_fps") or 15)
        folder.mkdir(parents=True, exist_ok=True)
        out = _unique_path(folder / f"{stem[:120]}.gif")
        if on_status:
            on_status("Making the GIF...", 0.0)
        ok, err = self._convert_gif(ffmpeg, src, out, start, length, width, fps, on_status)
        if self.cancelled:
            out.unlink(missing_ok=True)
            res.cancelled, res.ok, res.files = True, False, []
            return res
        if not ok:
            out.unlink(missing_ok=True)
            return fail(err)
        res.ok, res.kind, res.error, res.raw = True, "", "", ""
        res.files = [str(out)]
        if sw and sh:
            ow = min(width, sw)
            res.resolution = f"{ow}x{int(round(sh * ow / sw / 2) * 2)}"
        return res

    @staticmethod
    def _probe(ffmpeg, src):
        """(duration in seconds or None, width, height) of a media file."""
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(src)], capture_output=True, text=True,
                               timeout=30, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
                               encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):
            return None, None, None
        text = r.stderr or ""
        dur = None
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
        if m:
            dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        w = h = None
        v = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", text)
        if v:
            w, h = int(v.group(1)), int(v.group(2))
        return dur, w, h

    def _convert_gif(self, ffmpeg, src, out, start, length, width, fps, on_status):
        cmd = build_gif_command(ffmpeg, src, out, start, length, width, fps)
        total = length
        lines = []
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                         errors="replace", creationflags=NO_WINDOW)
            for raw in self.proc.stdout:
                line = raw.strip()
                if line.startswith(("out_time_us=", "out_time_ms=")):
                    try:
                        t = int(line.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        continue
                    if total and on_status:
                        on_status("Making the GIF...", min(99.0, t / total * 100))
                elif "=" not in line and line:
                    lines.append(line)
            code = self.proc.wait()
        except OSError as e:
            return False, f"Could not start ffmpeg: {e}"
        if self.cancelled:
            return False, "cancelled"
        if code != 0 or not out.exists() or out.stat().st_size == 0:
            if code == 0:
                return False, "The chosen time range doesn't contain any video. Check From and To."
            return False, "ffmpeg could not make the GIF: " + (lines[-1] if lines else f"code {code}")
        return True, ""

    # ---- a GIF / video file with a known address (Giphy, Tenor, direct links, scraped pages)
    def _run_media(self, media, opts, on_progress, on_status) -> Result:
        res = Result()
        folder = Path(opts["folder"])
        folder.mkdir(parents=True, exist_ok=True)
        stem = (clean_filename(opts.get("name") or "") or clean_filename(media.get("title") or "") or "gif")[:120]
        referer = f"{urlparse(media.get('gif') or media.get('video')).scheme}://{urlparse(media.get('gif') or media.get('video')).netloc}/"
        tmp = folder / (".vd_gif_" + uuid.uuid4().hex[:8])

        def fail(msg, kind="network"):
            res.ok, res.files, res.error, res.raw, res.kind = False, [], msg, msg, kind
            return res

        try:
            if opts.get("mode") == "gif":
                trimmed = opts.get("gif_start") is not None or opts.get("gif_end") is not None
                if opts.get("gif_original") and media.get("gif") and not trimmed:
                    out = _unique_path(folder / f"{stem}.gif")
                    ok, err = self._http_download(media["gif"], out, on_progress, referer)
                    if self.cancelled:
                        out.unlink(missing_ok=True)
                        res.cancelled = True
                        return res
                    if not ok:
                        out.unlink(missing_ok=True)
                        return fail(err)
                    res.ok, res.files = True, [str(out)]
                    if media.get("width") and media.get("height"):
                        res.resolution = f"{media['width']}x{media['height']}"
                    return res
                src_url = media.get("video") or media.get("gif")
                ext = Path(urlparse(src_url).path).suffix or ".mp4"
                tmp.mkdir(parents=True, exist_ok=True)
                src = tmp / f"source{ext}"
                ok, err = self._http_download(src_url, src, on_progress, referer)
                if self.cancelled:
                    res.cancelled = True
                    return res
                if not ok:
                    return fail(err)
                return self._finish_gif(src, folder, stem, opts, res, on_status)

            # saving it as a video: the small looping video is better than the big GIF
            src_url = media.get("video") or media.get("gif")
            ext = Path(urlparse(src_url).path).suffix or ".mp4"
            out = _unique_path(folder / f"{stem}{ext}")
            ok, err = self._http_download(src_url, out, on_progress, referer)
            if self.cancelled:
                out.unlink(missing_ok=True)
                res.cancelled = True
                return res
            if not ok:
                out.unlink(missing_ok=True)
                return fail(err)
            res.ok, res.files = True, [str(out)]
            if media.get("width") and media.get("height"):
                res.resolution = f"{media['width']}x{media['height']}"
            return res
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _http_download(self, url, dest, on_progress=None, referer=None, max_bytes=300 * 1024 * 1024):
        """Download one file. Returns (ok, error message)."""
        if not _is_http(url):
            return False, "This link doesn't point to a downloadable file."
        headers = {"User-Agent": _BROWSER_UA, "Accept": "*/*"}
        if referer:
            headers["Referer"] = referer
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as fh:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if ctype.startswith("text/html"):
                    return False, "The link opened a web page, not a file. Try the link of the GIF or video itself."
                total = int(resp.headers.get("Content-Length") or 0)
                done, t0, last_report = 0, time.time(), 0.0
                while True:
                    if self.cancelled:
                        return False, "cancelled"
                    chunk = resp.read(128 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if done > max_bytes:
                        return False, "The file is too big (over 300 MB)."
                    now = time.time()
                    if on_progress and total and now - last_report > 0.1:
                        last_report = now
                        speed = done / max(now - t0, 0.001)
                        eta = (total - done) / speed if speed else 0
                        on_progress(done / total * 100, f"{speed / 1048576:.1f}MiB/s",
                                    format_time(eta).rjust(5, "0"), 1)
        except Exception as e:
            return False, f"Couldn't download the file: {e}"
        if str(dest).lower().endswith(".gif"):
            with open(dest, "rb") as fh:
                if fh.read(4) != b"GIF8":
                    return False, "That link didn't return a real GIF file."
        return True, ""