#!/usr/bin/env python3
"""Clip Studio: local web UI around the yt-dlp CLI. Run: python3 app.py [--port N], open http://127.0.0.1:8765"""
import argparse
import errno
import hashlib
import http.client
import json
import logging
import logging.handlers
import os
import platform
import queue
import re
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST, PORT = "127.0.0.1", 8765  # PORT is replaced by --port at startup; the Host/Origin check reads it
VERSION = os.environ.get("CLIP_STUDIO_VERSION") or "2.0.0"
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
PLATFORM = "windows" if WINDOWS else "mac" if MAC else "linux"
# PyInstaller onefile unpacks index.html + assets/ into sys._MEIPASS
HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent)


def default_data_dir():
    """Per-OS home for settings.json, the managed bin/ and logs/. macOS path is unchanged from 1.x."""
    if MAC:
        return Path.home() / "Library" / "Application Support" / "Clip Studio"
    if WINDOWS:
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Clip Studio"
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    return (Path(xdg) if os.path.isabs(xdg) else Path.home() / ".config") / "clip-studio"


DATA_DIR = Path(os.environ.get("CLIP_STUDIO_DATA") or default_data_dir())  # CLIP_STUDIO_DATA: tests, portable setups
SETTINGS_FILE = Path(os.environ.get("CLIP_STUDIO_SETTINGS")  # override for testing or a portable setup
                     or DATA_DIR / "settings.json")  # survives app updates
DEFAULTS = {
    "folder": str(Path.home() / "Downloads" / "Clip Studio"),
    "template": "%(uploader)s - %(title).80s [%(id)s].%(ext)s",
    "mode": "video",          # video | audio
    "quality": "best",        # best | 1080 | 720 | 480
    "audio_format": "mp3",    # mp3 | m4a
    "no_watermark": True,
    "thumbnail": False,
    "info_json": False,
    "subfolder_by_uploader": False,
    "cookies_browser": "",    # "" | chrome | safari | firefox | edge | brave: used only on retry
    "tikwm_fallback": False,  # last resort: third-party tikwm.com API (sends the link to tikwm.com)
    "extra_args": "",
}
BROWSERS = ("", "chrome", "safari", "firefox", "edge", "brave")
# Current desktop Chrome UA. TikTok sometimes blocks yt-dlp's default fingerprint (yt-dlp issue #17604);
# retrying with a plain browser UA is the documented workaround. Update when Chrome moves on.
CHROME_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36")
TIKTOK_HOST = re.compile(r"^https?://([\w-]+\.)*tiktok\.com/", re.I)
jobs, lock = {}, threading.Lock()
last_seen = time.time()  # updated on every request; the Mac app launcher exits the server when the window is gone
private = {}  # job id -> {"settings", "info_path", "thumb": (bytes, content type)}: never sent to the browser
fetch_q, download_q = queue.Queue(), queue.Queue()
INFO_DIR = Path(tempfile.gettempdir()) / "clip-studio-info"
ASSETS = {"logo.svg", "icon.svg"}
MAX_LINKS = 500           # per paste; more than this is almost certainly a mistake
FETCH_TIMEOUT = 120       # seconds for one yt-dlp metadata read
DOWNLOAD_TIMEOUT = 3600   # hard cap for one yt-dlp download
YTDLP_RELEASE = os.environ.get("CLIP_STUDIO_YTDLP_RELEASE") or "https://github.com/yt-dlp/yt-dlp/releases/latest/download"
UPDATE_EVERY = 24 * 3600
log = logging.getLogger("clip-studio")
log.addHandler(logging.NullHandler())

NO_NET = "No internet connection, or TikTok can't be reached right now. Check your connection, then press Retry."
TIMED_OUT = "The connection timed out. Check your internet connection, then press Retry."
DISK_FULL = "The disk is full. Free up some space, then press Retry."
NOT_WRITABLE = "Clip Studio can't write to the save folder. Pick another folder in Settings, then press Retry."
NO_FFMPEG = "Audio mode needs ffmpeg, which is missing. Reinstall Clip Studio, or switch to Video mode."
NO_YTDLP = "The downloader is missing. Clip Studio is setting it up again; press Retry in a minute."


class DownloadError(Exception):
    pass


class InstallError(Exception):
    pass


# ---- logging, network and process helpers (cross-platform) ----

def setup_logging():
    """Errors and tracebacks go to <data dir>/logs/clip-studio.log (small, rotated). Falls back to stderr."""
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    try:
        (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(DATA_DIR / "logs" / "clip-studio.log", maxBytes=1_000_000,
                                                       backupCount=2, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler(sys.stderr) if sys.stderr else logging.NullHandler()
    handler.setFormatter(fmt)
    log.addHandler(handler)
    threading.excepthook = lambda a: log.error("uncaught error in thread %s", a.thread and a.thread.name,
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    return handler


def ssl_context():
    """Frozen builds can miss the CA bundle their OpenSSL was compiled with; fall back to the system's."""
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats().get("x509_ca"):
        for bundle in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                       "/etc/ssl/ca-bundle.pem"):
            if os.path.isfile(bundle):
                try:
                    ctx.load_verify_locations(bundle)
                    break
                except (OSError, ssl.SSLError):
                    continue
    return ctx


SSL_CONTEXT = ssl_context()
NET_ERRORS = (OSError, ValueError, http.client.HTTPException)  # URLError, timeouts, resets, IncompleteRead, bad URL


def http_open(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT)


def net_error_message(e):
    """Human sentence for a failed web request."""
    if isinstance(e, urllib.error.HTTPError):
        return f"The server answered with an error (HTTP {e.code}). Press Retry later."
    reason = getattr(e, "reason", e)
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
        return TIMED_OUT
    if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(reason):
        return "Secure connection failed (certificate problem). Check your computer's date and time, then press Retry."
    if isinstance(reason, OSError) and reason.errno == errno.ENOSPC:
        return DISK_FULL
    return NO_NET


def os_error_message(e):
    """Human sentence for a failed file operation."""
    if e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112):
        return DISK_FULL
    if isinstance(e, PermissionError) or e.errno in (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOTDIR):
        return NOT_WRITABLE + (f" ({e.filename})" if e.filename else "")
    if isinstance(e, (urllib.error.URLError, socket.timeout, ConnectionError, socket.gaierror)):
        return net_error_message(e)
    return f"Could not save the file: {e.strerror or e}"


def tool_dirs():
    dirs = [str(DATA_DIR / "bin")]
    if os.environ.get("CLIP_STUDIO_BIN"):
        dirs.append(os.environ["CLIP_STUDIO_BIN"])
    return dirs


def tool_path(name):
    """Lookup order: <data dir>/bin, $CLIP_STUDIO_BIN, PATH. Returns the full path or None."""
    for d in tool_dirs():
        found = shutil.which(name, path=d)
        if found:
            return found
    return shutil.which(name)


def tool_env():
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env["PATH"] = os.pathsep.join(tool_dirs() + [os.environ.get("PATH", "")])  # yt-dlp finds the bundled ffmpeg
    return env


def popen(cmd, **kw):
    """Start a tool with no console window (Windows), utf-8 text I/O that never crashes on odd bytes, in its own
    process group so the whole tree (PyInstaller bootloader + child, ffmpeg) can be stopped."""
    exe = cmd[0]
    if exe in ("yt-dlp", "ffmpeg", "ffprobe"):
        exe = tool_path(exe)
        if not exe:
            if cmd[0] == "yt-dlp":
                engine_lost()
                raise DownloadError(NO_YTDLP)
            raise DownloadError(NO_FFMPEG if cmd[0] == "ffmpeg" else "ffprobe is missing. Reinstall Clip Studio.")
    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if WINDOWS else {"start_new_session": True}
    return subprocess.Popen([exe] + list(cmd[1:]), stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                            env=tool_env(), **extra, **kw)


def kill_tree(proc):
    if proc.poll() is not None:
        return
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(5)
    except (OSError, subprocess.TimeoutExpired):
        try:
            if not WINDOWS:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.kill()
            proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass


running, running_lock = {}, threading.Lock()  # live tool processes -> {"job": id, "parts": set of temp files}
current = threading.local()  # current.job_id: the job this worker thread is handling


def cancelled():
    job_id = getattr(current, "job_id", None)
    with lock:
        return job_id is not None and job_id not in jobs


def track(proc):
    with running_lock:
        running[proc] = {"job": getattr(current, "job_id", None), "parts": set()}


def untrack(proc):
    with running_lock:
        return running.pop(proc, {"parts": set()})


def remove_parts(parts):
    for part in parts:
        for p in {part, part + ".ytdl", re.sub(r"\.part$", "", part) + ".ytdl"}:
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass


def stop_jobs_processes(ids):
    with running_lock:
        procs = [p for p, meta in running.items() if meta["job"] in ids]
    for p in procs:
        kill_tree(p)


def shutdown(code=0):
    """Stop every tool process (so no download keeps running headless), remove their partial files, exit."""
    with running_lock:
        items = list(running.items())
    for proc, meta in items:
        kill_tree(proc)
        remove_parts(meta["parts"])
    logging.shutdown()
    os._exit(code)


def run_capture(cmd, timeout, cwd=None):
    """Run a tool, return (returncode, stdout, stderr). Kills the whole tree on timeout (raises TimeoutExpired)."""
    proc = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    track(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            pass
        raise
    finally:
        untrack(proc)
    return proc.returncode, out or "", err or ""


def launch(cmd):
    """Fire-and-forget a desktop helper (Finder/Explorer/file manager). Returns an error sentence or ''."""
    try:
        extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if WINDOWS else {}
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                **extra)
        threading.Thread(target=proc.wait, daemon=True).start()  # reap it, no zombie
        return ""
    except OSError as e:
        return f"Could not open the file manager: {e.strerror or e}"


def reveal(path):
    """Show a file (or slideshow folder) in the OS file manager."""
    p = str(path)
    if MAC:
        return launch(["open", "-R", p])
    if WINDOWS:
        return launch(f'explorer /select,"{p}"')  # explorer's own parser: a list would get escaped wrongly
    return launch(["xdg-open", str(Path(p).parent)])


def open_folder(path):
    p = str(path)
    if MAC:
        return launch(["open", p])
    if WINDOWS:
        return launch(["explorer", p])
    return launch(["xdg-open", p])


# ---- downloader: managed yt-dlp (install once, refresh daily) ----

engine = {"state": "checking", "message": "", "ytdlp_version": ""}  # checking: quick start-up check, no banner
engine_cv = threading.Condition()
_engine_thread = None


def set_engine(**kw):
    with engine_cv:
        engine.update(kw)
        engine_cv.notify_all()


def engine_info():
    with engine_cv:
        return dict(engine)


def ytdlp_asset():
    if MAC:
        return "yt-dlp_macos"
    if WINDOWS:
        return "yt-dlp.exe"
    return "yt-dlp_linux_aarch64" if platform.machine().lower() in ("aarch64", "arm64") else "yt-dlp_linux"


def managed_ytdlp():
    return DATA_DIR / "bin" / ("yt-dlp.exe" if WINDOWS else "yt-dlp")


def ytdlp_version(path):
    try:
        code, out, _ = run_capture([path, "--version"], timeout=60)
        return out.strip().splitlines()[0] if code == 0 and out.strip() else ""
    except (OSError, subprocess.TimeoutExpired, DownloadError):
        return ""


def install_ytdlp():
    """Download the official standalone yt-dlp, check it against SHA2-256SUMS from the same release, and move it
    into place atomically (a crash never leaves a half-written binary). Raises InstallError/OSError."""
    asset = ytdlp_asset()
    req = lambda url: urllib.request.Request(url, headers={"User-Agent": f"ClipStudio/{VERSION}"})  # noqa: E731
    with http_open(req(f"{YTDLP_RELEASE}/SHA2-256SUMS"), 30) as r:
        sums = r.read(1_000_000).decode("utf-8", "replace")
    want = None
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == asset:
            want = parts[0].lower()
    if not want:
        raise InstallError(f"the release has no checksum for {asset}")
    dest = managed_ytdlp()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.download")
    digest = hashlib.sha256()
    try:
        with http_open(req(f"{YTDLP_RELEASE}/{asset}"), 30) as r, open(tmp, "wb") as f:
            total = 0
            while chunk := r.read(1 << 16):
                total += len(chunk)
                if total > 400_000_000:
                    raise InstallError("the download is far larger than expected")
                digest.update(chunk)
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        if digest.hexdigest() != want:
            raise InstallError("checksum mismatch: the download was corrupted or tampered with")
        os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return dest


def install_error_message(e):
    if isinstance(e, InstallError):
        return f"Could not set up the downloader: the download didn't check out. Press Retry.\n{e}"
    if isinstance(e, urllib.error.HTTPError):
        return f"GitHub answered with an error (HTTP {e.code}) while setting up the downloader. Press Retry later."
    if isinstance(e, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException)):
        return "Could not set up the downloader. " + net_error_message(e)
    if isinstance(e, OSError):
        return f"Could not set up the downloader: {os_error_message(e)}"
    return f"Could not set up the downloader. Press Retry.\n{e}"


def maybe_update(path):
    """`yt-dlp -U` at most once per 24h: TikTok breaks old versions. Failure keeps the current copy."""
    stamp = path.with_name(".yt-dlp-update-check")
    try:
        if time.time() - stamp.stat().st_mtime < UPDATE_EVERY:
            return
    except OSError:
        pass
    set_engine(state="updating", message="Updating the downloader…")
    try:
        code, out, err = run_capture([str(path), "-U"], timeout=300)
        if code == 0:
            stamp.touch()
        else:
            log.warning("yt-dlp -U failed (%s): %s", code, (err or out).strip()[-500:])
    except (OSError, subprocess.TimeoutExpired, DownloadError) as e:
        log.warning("yt-dlp -U failed: %s", e)
    set_engine(state="ready", message="", ytdlp_version=ytdlp_version(str(path)))


def setup_engine():
    """Make sure a working yt-dlp exists, installing the official build when needed. Never raises."""
    try:
        set_engine(state="checking", message="")
        managed = managed_ytdlp()
        packaged = bool(os.environ.get("CLIP_STUDIO_BIN"))  # packaged app: always prefer the managed copy
        if not managed.exists() and (packaged or not tool_path("yt-dlp")):
            set_engine(state="installing", message="Setting up (one time)…", ytdlp_version="")
            try:
                install_ytdlp()
                log.info("installed yt-dlp into %s", managed)
            except Exception as e:  # noqa: BLE001
                log.warning("yt-dlp install failed: %r", e)
                fallback = tool_path("yt-dlp")
                if not fallback:
                    set_engine(state="failed", message=install_error_message(e))
                    return
        path = tool_path("yt-dlp")
        if not path:
            set_engine(state="failed", message="The downloader could not be found. Press Retry.")
            return
        set_engine(state="ready", message="", ytdlp_version=ytdlp_version(path))
        if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(managed)):
            maybe_update(managed)
    except Exception:  # noqa: BLE001
        log.exception("engine setup crashed")
        set_engine(state="failed", message="Could not set up the downloader. Press Retry.")


def start_engine(force=False):
    """Start setup in the background unless it is running. Without force only a 'missing' engine is set up."""
    global _engine_thread
    with engine_cv:
        if _engine_thread and _engine_thread.is_alive():
            return False
        if not force and engine["state"] not in ("missing", "checking"):
            return False
        if engine["state"] == "failed":
            engine.update(state="missing", message="")
        _engine_thread = threading.Thread(target=setup_engine, daemon=True, name="engine")
        _engine_thread.start()
        return True


def engine_lost():
    """yt-dlp vanished after setup (deleted, antivirus): set it up again."""
    with engine_cv:
        if engine["state"] in ("ready", "updating"):
            engine.update(state="missing", message="")
    start_engine()


def wait_engine(timeout=900):
    """Jobs added while the engine is being set up wait here instead of failing."""
    start_engine()
    with engine_cv:
        ok = engine_cv.wait_for(lambda: engine["state"] not in ("missing", "installing", "checking"), timeout)
        state, message = engine["state"], engine["message"]
    if not ok:
        raise DownloadError("The downloader is still being set up. Press Retry in a moment.")
    if state == "failed":
        raise DownloadError(message or "The downloader is not set up. Press Retry.")


# ---- settings ----

def check_setting(key, value):
    """Return the cleaned value, or raise ValueError with a human message."""
    if isinstance(DEFAULTS[key], bool):
        if isinstance(value, bool):
            return value
        raise ValueError(f"{key} must be true or false")
    if key == "quality":
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if isinstance(value, str) and (value == "best" or re.fullmatch(r"[1-9][0-9]{1,4}", value)):
            return value
        raise ValueError(f"unknown quality: {value!r}")
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    if "\0" in value:
        raise ValueError(f"{key} contains an invalid character")
    if key == "mode" and value not in ("video", "audio") or key == "audio_format" and value not in ("mp3", "m4a"):
        raise ValueError(f"unknown {key.replace('_', ' ')}: {value!r}")
    if key == "cookies_browser" and value not in BROWSERS:
        raise ValueError(f"unknown browser: {value!r}")
    if key in ("folder", "template"):
        value = value.strip()
        if not value:
            raise ValueError(f"{key} can't be empty")
    if key == "extra_args":
        split_args(value)
    return value


def load_settings():
    """Saved settings, with anything missing, unknown or invalid (old versions, hand edits) replaced by defaults."""
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(DEFAULTS)
    except (OSError, ValueError) as e:
        log.warning("settings file unreadable, using defaults: %s", e)
        return dict(DEFAULTS)
    s = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return s
    for key in DEFAULTS:
        if key in raw:
            try:
                s[key] = check_setting(key, raw[key])
            except ValueError as e:
                log.warning("ignoring saved setting: %s", e)
    return s


def save_settings(s):
    """Atomic write: a crash or full disk never leaves a truncated settings.json."""
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_name(f".{SETTINGS_FILE.name}.tmp")
    try:
        tmp.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, SETTINGS_FILE)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def check_folder(folder):
    """Create the save folder if needed and make sure it can take files. Returns an error sentence or ''."""
    path = Path(os.path.expanduser(folder))
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".clip-studio-write-test"):
            pass
    except OSError as e:
        if e.errno == errno.ENOSPC:
            return DISK_FULL
        return f"Can't save into that folder ({e.strerror or e}). Pick another one."
    return ""


def split_args(text):
    """Extra yt-dlp arguments. Windows paths keep their backslashes."""
    if WINDOWS:
        return [a[1:-1] if len(a) > 1 and a[0] == a[-1] and a[0] in "\"'" else a for a in shlex.split(text, posix=False)]
    return shlex.split(text)


# ---- links and commands ----

def normalize_url(url):
    if not re.match(r"^https?://\S+$", url):
        raise ValueError(f"not an http(s) link: {url!r}")
    # yt-dlp's short-link extractor only matches www.tiktok.com/t/..., not tiktok.com/t/ or m.tiktok.com/t/
    return re.sub(r"^https?://(?:m\.)?tiktok\.com/t/", "https://www.tiktok.com/t/", url, flags=re.I)


def resolve_tiktok(url):
    """Turn short/mobile TikTok links into the canonical www.tiktok.com/@user/video/ID that yt-dlp's TikTok
    extractor reads. Needed because the generic extractor (which used to follow these redirects) is off."""
    if not TIKTOK_HOST.match(url):
        return url
    original = url
    if re.match(r"^https?://(vm|vt)\.tiktok\.com/|^https?://[^/]+/t/", url, re.I):
        # same trick yt-dlp's TikTokVM extractor uses: TikTok redirects crawlers without a JS challenge
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "facebookexternalhit/1.1"})
        try:
            with http_open(req, 20) as r:
                url = r.url
        except NET_ERRORS as e:
            raise DownloadError(f"Could not open the short link. {net_error_message(e)}")
    m = re.search(r"/(?:@([\w.-]*)/)?(?:video|photo|v)/(\d+)", urllib.parse.urlsplit(url).path)
    if m:
        return f"https://www.tiktok.com/@{m.group(1) or ''}/video/{m.group(2)}"
    if re.match(r"^https?://(www\.)?tiktok\.com/(@[\w.-]+/(live|collection)|music|tag|sticker)", url):
        return url  # other TikTok pages yt-dlp handles itself
    if url != original:
        raise DownloadError(f"The short link no longer points to a video (it lands on {url}). The video was probably removed, or the link expired.")
    raise DownloadError(f"This TikTok page is not a video ({url}). Paste the link of the video itself.")


COMMON = ["--use-extractors", "default,-generic",  # never fall back to scraping whatever HTML page a link lands on
          "--socket-timeout", "30", "--encoding", "utf-8"]


def build_cmd(url, s):
    """Turn one URL plus settings into a yt-dlp argument list."""
    url = normalize_url(url)
    if s["cookies_browser"] not in BROWSERS:
        raise ValueError(f"unknown browser: {s['cookies_browser']!r}")
    template = s["template"]
    if s["subfolder_by_uploader"]:
        template = "%(uploader)s/" + template
    cmd = ["yt-dlp", "--newline", "--progress", "--no-playlist", "--no-simulate", *COMMON,
           "-P", os.path.expanduser(s["folder"]), "-o", template,
           "--progress-template", "download:PROG %(progress._percent_str)s|%(progress.tmpfilename)s",
           "--print", "after_move:FMT %(format_id)s %(format_note)s",
           "--print", "after_move:FILE %(filepath)s"]
    if s["mode"] == "audio":
        cmd += ["-x", "--audio-format", s["audio_format"]]
    else:
        # "?" keeps formats whose height/note is unknown (TikTok's watermarked rendition has neither height nor clean note)
        height = "" if s["quality"] == "best" else f"[height<=?{int(s['quality'])}]"
        if s["no_watermark"]:
            cmd += ["-f", f"b{height}[format_note!*=?watermarked]/b{height}/b"]
        else:
            cmd += ["-f", f"b[format_note*=watermarked]/b{height}"]
    if s["thumbnail"]:
        cmd.append("--write-thumbnail")
    if s["info_json"]:
        cmd.append("--write-info-json")
    cmd += split_args(s["extra_args"])
    return cmd + ["--", url]


def attempts(base, s):
    """yt-dlp commands to try in order (base command first). Only 'method broke' failures move on to the next one."""
    cmds = [base, base[:-2] + ["--user-agent", CHROME_UA] + base[-2:]]
    if s["cookies_browser"]:
        cmds.append(base[:-2] + ["--cookies-from-browser", s["cookies_browser"]] + base[-2:])
    return cmds


def extract_links(text):
    """Pull TikTok links out of any pasted text. Returns (links, duplicates, ignored) in paste order."""
    links, keys, duplicates, ignored = [], set(), [], []
    for token in re.split(r"[\s,;<>\"'`|]+", text):
        token = token.strip("([{").rstrip(".,;:!?)]}")
        if not token:
            continue
        if re.match(r"^(https?://)?([\w-]+\.)*tiktok\.com(/|$)", token, re.I):
            url = token if re.match(r"^https?://", token, re.I) else "https://" + token
            parts = urllib.parse.urlsplit(url)
            vid = re.search(r"/(?:video|photo|v)/(\d+)", parts.path)
            key = vid.group(1) if vid else (parts.netloc.lower().removeprefix("www.") + parts.path.rstrip("/"))
            if key in keys:
                duplicates.append(url)
            elif len(links) >= MAX_LINKS:
                ignored.append({"text": url, "reason": f"Too many links at once (limit {MAX_LINKS})"})
            else:
                keys.add(key)
                links.append(url)
        elif re.match(r"^(https?://|www\.)\S+", token, re.I) or re.match(r"^[\w-]+(\.[\w-]+)+/\S*", token):
            ignored.append({"text": token, "reason": "Not a TikTok link"})
    return links, duplicates, ignored[:200]


def watermark_preview(info, s):
    """What the download will be, judged from the formats TikTok offers: clean | watermarked | audio | unknown."""
    if s["mode"] == "audio":
        return "audio"
    video = [f for f in info.get("formats") or [] if f.get("vcodec") not in (None, "none")]
    marked = [f for f in video if "watermark" in (f.get("format_note") or "").lower()]
    clean = [f for f in video if f not in marked]
    if s["no_watermark"]:
        return "clean" if clean else ("watermarked" if marked else "unknown")
    return "watermarked" if marked else ("clean" if clean else "unknown")


BROKEN = ("TikTok blocked or changed the download method. Press Retry in a while: Clip Studio updates its "
          "downloader daily, and TikTok fixes usually ship within days.")
PRIVATE = ("This post is private, doesn't exist, or needs a TikTok account. If you can see it while signed in to TikTok "
           "in your browser, turn on \"Use my browser's sign-in when trying again\" (Settings > Advanced) and press Retry.")
ERRORS = [  # (regex on yt-dlp output, kind, message). First match wins.
    (r"No space left on device|Errno 28\b|ENOSPC|not enough space on the disk|WinError 112",
     "disk", DISK_FULL),
    (r"Permission denied|Errno 13\b|Read-only file system|Errno 30\b|Access is denied|WinError 5\b",
     "folder", NOT_WRITABLE),
    (r"Failed to resolve|getaddrinfo failed|nodename nor servname|Name or service not known|name resolution|"
     r"Network is unreachable|No route to host|Connection refused|Errno 8\b|Errno -[235]\b|Errno 11001|"
     r"Remote end closed|Connection aborted|Connection reset|TransportError|urlopen error",
     "network", NO_NET),
    (r"timed out|TimeoutError|Read timeout", "network", TIMED_OUT),
    (r"IP address is blocked|status code 10204",
     "unavailable", "TikTok won't serve this video (status 10204): it was deleted, or it's blocked for your IP or region. "
                    "If it plays in your browser, turn on \"Use my browser's sign-in when trying again\" (Settings > Advanced)."),
    (r"status code 10216|status code 10222|requiring login|private (post|video|account)|This video is private|do not have permission to view",
     "private", PRIVATE),
    (r"not available in your (country|region)|geo.?restrict",
     "region", "This video is not available in your region."),
    (r"Video not available|status code \d+|has been removed",
     "unavailable", "This video is not available: it was deleted or the link is wrong."),
    (r"Unsupported URL: https?://(www\.)?tiktok\.com/?(\?|$)|tiktok\.com/(\?|login|foryou)",
     "unavailable", "The short link no longer points to a video (it lands on TikTok's home or login page). The video was probably removed."),
    (r"Unsupported URL|No suitable extractor",
     "unsupported", "That link is not a video Clip Studio can read. Paste the link of the video itself."),
    (r"No video formats found",
     "broken", "TikTok returned no video or photos for this post. If other posts fail too, " + BROKEN[0].lower() + BROKEN[1:]),
    (r"Unexpected response from webpage request|Unable to extract|Unable to solve JS challenge|HTTP Error 403|Got HTML|no video stream",
     "broken", BROKEN),
    (r"\blog ?in\b|private", "private", PRIVATE),
]


def classify(output, url=""):
    for pattern, kind, message in ERRORS:
        if re.search(pattern, output, re.I):
            return kind, message
    return "broken", "Download failed."


def verify_media(path, mode):
    """Reject files that are not real media (e.g. an HTML error page saved as .mp4)."""
    p = Path(path)
    head = p.read_bytes()[:512].lstrip().lower() if p.is_file() else b""
    if not head:
        raise DownloadError("Got an empty file instead of a video")
    if head.startswith((b"<!doctype", b"<html", b"<?xml", b"{")) or b"<html" in head:
        p.unlink()
        raise DownloadError("Got HTML (a web page) instead of a video file; deleted it")
    if not tool_path("ffprobe"):
        log.warning("ffprobe missing: skipped the stream check for %s", p.name)
        return
    try:
        _, out, _ = run_capture(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                                 str(p)], timeout=60)
    except (OSError, subprocess.TimeoutExpired, DownloadError) as e:
        log.warning("ffprobe failed on %s: %s", p.name, e)
        return
    streams = out.split()
    if ("audio" if mode == "audio" else "video") not in streams:
        p.unlink()
        raise DownloadError(f"Downloaded file has no {'audio' if mode == 'audio' else 'video'} stream; deleted it")


def run_ytdlp(cmd, report, timeout=None):
    """Run one yt-dlp command. Returns (path or None, output tail). Stopped (and its partial file removed) when
    its job is deleted, or after the timeout."""
    proc = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    track(proc)
    timed_out = threading.Event()

    def expire():
        timed_out.set()
        kill_tree(proc)
    timer = threading.Timer(timeout or DOWNLOAD_TIMEOUT, expire)
    timer.daemon = True
    timer.start()
    path, tail = None, []
    try:
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("PROG "):
                pct, _, part = line[5:].partition("|")
                if part and part != "NA":
                    with running_lock:
                        running.get(proc, {"parts": set()})["parts"].add(part.strip())
                report(status="downloading", progress=pct.strip())
            elif line.startswith("FMT "):
                # the format actually saved: TikTok tags its watermarked rendition in format_note
                report(watermark="watermarked" if "watermark" in line.lower() else "clean")
            elif line.startswith("FILE "):
                path = line[5:]
            elif line:
                tail = (tail + [line])[-6:]
        proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            kill_tree(proc)
        meta = untrack(proc)
    if proc.returncode != 0 and (cancelled() or timed_out.is_set()):
        remove_parts(meta["parts"])  # otherwise kept: yt-dlp resumes .part files on Retry
    if timed_out.is_set():
        tail.append(f"The download took longer than {(timeout or DOWNLOAD_TIMEOUT) // 60} minutes and was stopped (timed out).")
    return (path if proc.returncode == 0 else None), "\n".join(tail)


def parse_slideshow(html):
    """Photo-slideshow data from a TikTok post page, or None. yt-dlp has no slideshow support, but the page it
    fetched (after solving TikTok's JS challenge) holds itemStruct.imagePost with every slide in order."""
    m = re.search(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        item = json.loads(m.group(1))["__DEFAULT_SCOPE__"]["webapp.video-detail"]["itemInfo"]["itemStruct"]
        images = [{"urls": sorted((u for u in (img.get("imageURL") or {}).get("urlList") or []
                                   if isinstance(u, str) and u.startswith("https://")),
                                  key=lambda u: ".jpeg" not in u),  # jpeg mirrors first, as cobalt does
                   "width": img.get("imageWidth"), "height": img.get("imageHeight")}
                  for img in (item.get("imagePost") or {}).get("images") or []]
        if not images:
            return None
        music = item.get("music") or {}
        return {"id": str(item.get("id") or ""), "author": str((item.get("author") or {}).get("uniqueId") or ""),
                "images": images, "audio": music.get("playUrl") or "", "audio_title": music.get("title") or ""}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def fetch_info(url, s):
    """Read a post's metadata without downloading it. Returns (info dict, canonical url) or raises DownloadError.
    Slideshows come back with info["slideshow"] set (see parse_slideshow)."""
    try:
        url = resolve_tiktok(normalize_url(url))
    except ValueError as e:
        raise DownloadError(f"That is not a web link.\n{e}")
    base = ["yt-dlp", "-J", "--no-playlist", "--ignore-no-formats-error", "--write-pages", *COMMON, "--", url]
    err = ""
    for cmd in attempts(base, s):
        if cancelled():
            raise DownloadError("Removed from the list.")
        pages = tempfile.mkdtemp(prefix="clip-studio-pages-")  # --write-pages writes into the working directory
        try:
            code, out, err = run_capture(cmd, FETCH_TIMEOUT, cwd=pages)
            dumps = sorted(Path(pages).glob("*.dump"), key=lambda f: f.stat().st_mtime, reverse=True)
            show = next(filter(None, (parse_slideshow(f.read_text(encoding="utf-8", errors="replace")) for f in dumps)), None)
        except subprocess.TimeoutExpired:
            raise DownloadError(f"TikTok took too long to answer ({FETCH_TIMEOUT} s). Check your connection, then press Retry.")
        except OSError as e:
            raise DownloadError(f"Could not run the downloader: {e.strerror or e}")
        finally:
            shutil.rmtree(pages, ignore_errors=True)
        if code == 0:
            try:
                info = json.loads(out)
                if not isinstance(info, dict):
                    raise ValueError("not an object")
            except ValueError:
                info, err = None, "yt-dlp returned unreadable metadata"
            if info is not None:
                # a slideshow with a licensed song still lists that song as an audio-only "format"
                has_video = any(f.get("vcodec") not in (None, "none") for f in info.get("formats") or [])
                if show and not has_video:
                    info["slideshow"] = show
                    return info, url
                if has_video:
                    return info, url
                err = "No video formats found"
        else:
            err = err.strip()
        if classify(err, url)[0] != "broken":
            break
    kind, message = classify(err, url)
    last = err.splitlines()[-1] if err else ""
    raise DownloadError(f"{message}\n{last}".strip())


IMAGE_TYPES = {b"\xff\xd8\xff": "jpg", b"\x89PNG": "png", b"RIFF": "webp", b"GIF8": "gif"}


def fetch_file(urls, dest_stem, kind, tries=3):
    """Download the first working URL (mirrors) to dest_stem + extension, retrying with backoff.
    Writes to a hidden temp file and renames, so a failure never leaves a half-written file. Returns the path or None.
    Raises OSError when the file can't be written (disk full, folder gone read-only)."""
    for attempt in range(tries):
        for src in urls:
            if cancelled():
                return None
            req = urllib.request.Request(src, headers={"User-Agent": CHROME_UA, "Referer": "https://www.tiktok.com/"})
            try:
                with http_open(req, 30) as r:
                    data = r.read(200_000_000)
                    ctype = r.headers.get_content_type()
            except NET_ERRORS:
                continue
            if kind == "image":
                ext = next((e for magic, e in IMAGE_TYPES.items() if data.startswith(magic)), None)
                if data[4:12] in (b"ftypheic", b"ftypmif1"):
                    ext = "heic"
            else:
                ext = {"audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac"}.get(ctype)
                ext = ext or ("mp3" if data[:3] == b"ID3" or data[:2] == b"\xff\xfb" else "m4a" if b"ftyp" in data[:12] else None)
            if not ext or not data:
                continue  # an HTML error page or empty body: try the next mirror
            tmp = dest_stem.parent / f".{dest_stem.name}.part"
            final = dest_stem.with_name(f"{dest_stem.name}.{ext}")
            try:
                tmp.write_bytes(data)
                os.replace(tmp, final)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            return final
        if attempt + 1 < tries:
            time.sleep(1 + attempt)
    return None


WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.I)


def safe_name(text, fallback="tiktok", limit=60):
    """A file/folder name that is valid on macOS, Windows and Linux: no separators, no '..', no reserved names,
    no trailing dot or space, short enough for Windows paths."""
    name = re.sub(r"[^\w.-]", "_", str(text or ""))[:limit].strip(". ")
    if not name:
        return fallback
    return f"_{name}" if WIN_RESERVED.match(name) else name


def slideshow_folder(show, s):
    author = safe_name(show["author"])
    base = Path(os.path.expanduser(s["folder"]))
    if s["subfolder_by_uploader"]:
        base = base / author
    return base / f"{author} - slideshow {safe_name(show['id'], 'post', 30)}"


def download_slideshow(show, s, report=lambda **kw: None):
    """Save every slide as 01.jpg, 02.jpg ... (slide order) plus the audio track if TikTok offers one, all in
    one folder per post. Slides already on disk are kept, so running it again only fills in what's missing.
    Returns (folder, note) or raises DownloadError listing the slides that failed."""
    folder = slideshow_folder(show, s)
    created = not folder.exists()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for leftover in folder.glob(".*.part"):  # from a run that was killed mid-write
            leftover.unlink(missing_ok=True)
        have = {f.stem for f in folder.iterdir() if not f.name.startswith(".")}
    except OSError as e:
        raise DownloadError(os_error_message(e))
    n = len(show["images"])
    width = max(2, len(str(n)))
    todo = [i for i in range(1, n + 1) if f"{i:0{width}d}" not in have]
    if not todo and (not show["audio"] or "audio" in have):
        return folder, "Already saved earlier"
    missing = []
    try:
        for k, i in enumerate(todo, 1):
            report(status="downloading", progress=f"{round(k / len(todo) * 100)}%")
            if not fetch_file(show["images"][i - 1]["urls"], folder / f"{i:0{width}d}", "image"):
                missing.append(i)
        note = ""
        if show["audio"] and "audio" not in have and not fetch_file([show["audio"]], folder / "audio", "audio"):
            note = "Audio track could not be downloaded"
    except OSError as e:
        raise DownloadError(os_error_message(e))
    if cancelled():
        raise DownloadError("Removed from the list.")
    if missing:
        if created and len(missing) == n:
            shutil.rmtree(folder, ignore_errors=True)  # nothing saved: don't leave an empty folder behind
        raise DownloadError(f"{len(missing)} of {n} photos failed: #{', #'.join(map(str, missing))}. "
                            "The rest are saved; press Retry to fetch the missing ones.")
    return folder, note


def fetch_thumbnail(info):
    """Thumbnail bytes for the preview card, or None. TikTok's CDN wants a browser UA and a tiktok.com referer.
    Tries at most 3 sources with short timeouts, so a dead network can't stall the card for minutes."""
    thumbs = [t.get("url") for t in info.get("thumbnails") or [] if isinstance(t, dict) and t.get("url")]
    sources = [u for u in [info.get("thumbnail")] + thumbs[::-1] if isinstance(u, str) and u.startswith("https://")]
    for src in list(dict.fromkeys(sources))[:3]:
        req = urllib.request.Request(src, headers={"User-Agent": CHROME_UA, "Referer": "https://www.tiktok.com/"})
        try:
            with http_open(req, 10) as r:
                ctype = r.headers.get_content_type()
                data = r.read(5_000_000)
            if ctype.startswith("image/") and data:
                return data, ctype
        except NET_ERRORS:
            continue
    return None


def tikwm_download(url, s):
    """Fallback: tikwm.com resolves the link server-side. Shortcut: ignores the file name template and audio format."""
    req = urllib.request.Request("https://www.tikwm.com/api/", headers={"User-Agent": CHROME_UA},
                                 data=urllib.parse.urlencode({"url": url, "hd": 1}).encode())
    with http_open(req, 30) as r:
        body = json.load(r)
    if not isinstance(body, dict) or body.get("code") != 0 or not isinstance(body.get("data"), dict):
        raise DownloadError(f"tikwm fallback: {(body.get('msg') if isinstance(body, dict) else '') or 'no video found'}")
    d = body["data"]
    if s["mode"] == "audio":
        media, ext = d.get("music"), "mp3"
    elif s["no_watermark"]:
        media, ext = d.get("hdplay") or d.get("play"), "mp4"
    else:
        media, ext = d.get("wmplay") or d.get("play"), "mp4"
    if not media or not isinstance(media, str):
        raise DownloadError("tikwm fallback returned no media link")
    media = urllib.parse.urljoin("https://www.tikwm.com/", media)
    author = safe_name((d.get("author") or {}).get("unique_id") if isinstance(d.get("author"), dict) else "")
    folder = Path(os.path.expanduser(s["folder"]))
    path = folder / f"{author} - {safe_name(d.get('id'), 'video', 30)} [tikwm].{ext}"
    tmp = path.with_name(f".{path.name}.part")
    req = urllib.request.Request(media, headers={"User-Agent": CHROME_UA})
    try:
        with http_open(req, 120) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 16):
                f.write(chunk)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return str(path)


def download(url, s, report=lambda **kw: None, info_path=None):
    """Download one link with fallbacks. Returns the saved file path or raises DownloadError.
    info_path: metadata saved by fetch_info, so the first try skips a second page fetch."""
    if s["mode"] == "audio" and not tool_path("ffmpeg"):
        raise DownloadError(NO_FFMPEG)
    try:
        Path(os.path.expanduser(s["folder"])).mkdir(parents=True, exist_ok=True)  # recreated if deleted meanwhile
    except OSError as e:
        raise DownloadError(os_error_message(e))
    try:
        url = normalize_url(url)
    except ValueError as e:
        raise DownloadError(f"That is not a web link.\n{e}")
    if info_path and Path(info_path).is_file():
        report(status="downloading", progress="")
        path, output = run_ytdlp(build_cmd(url, s)[:-2] + ["--load-info-json", str(info_path)], report)
        if path:
            try:
                verify_media(path, s["mode"])
                return path
            except DownloadError:
                pass  # fall through to a fresh fetch below
        elif classify(output, url)[0] in ("disk", "folder"):
            raise DownloadError(classify(output, url)[1])
    if cancelled():
        raise DownloadError("Removed from the list.")
    report(status="fetching")
    url = resolve_tiktok(url)
    output = ""
    for i, cmd in enumerate(attempts(build_cmd(url, s), s)):
        if cancelled():
            raise DownloadError("Removed from the list.")
        if i:
            report(status="retrying", progress=f"attempt {i + 1}")
        try:
            path, output = run_ytdlp(cmd, report)
        except OSError as e:
            raise DownloadError(f"Could not start the downloader: {e.strerror or e}")
        if path:
            try:
                verify_media(path, s["mode"])
                return path
            except DownloadError as e:
                output = str(e)
        if classify(output, url)[0] != "broken":
            break  # private/deleted/region/offline: retrying with other headers won't help
    kind, message = classify(output, url)
    if s["tikwm_fallback"] and TIKTOK_HOST.match(url) and kind in ("broken", "unavailable") and not cancelled():
        report(status="retrying", progress="tikwm fallback")
        try:
            path = tikwm_download(url, s)
            verify_media(path, s["mode"])
            report(watermark=watermark_tikwm(s))
            return path
        except (*NET_ERRORS, DownloadError) as e:
            output += f"\n{e}"
    last = output.strip().splitlines()[-1] if output.strip() else ""
    raise DownloadError(f"{message}\n{last}".strip())


def watermark_tikwm(s):
    return "audio" if s["mode"] == "audio" else ("clean" if s["no_watermark"] else "watermarked")


# ---- queue: fetch workers build preview cards, download workers save files ----

def remove_jobs(ids=None):
    """Drop jobs from your list (all of them when ids is None) and their temp metadata. Files already saved stay
    on disk. A job that is mid-fetch or mid-download is stopped and its partial file removed."""
    with lock:
        doomed = list(jobs) if ids is None else [i for i in dict.fromkeys(ids) if i in jobs]
        for job_id in doomed:
            jobs.pop(job_id)
            info_path = private.pop(job_id, {}).get("info_path")
            if info_path:
                try:
                    Path(info_path).unlink(missing_ok=True)
                except OSError:
                    pass
    if doomed:  # killing can take a few seconds: never block the request on it
        threading.Thread(target=stop_jobs_processes, args=(set(doomed),), daemon=True).start()
    return doomed


def update(job_id, **kw):
    with lock:
        if job_id in jobs:
            jobs[job_id].update(kw)


def new_job(url, auto, s):
    job_id = uuid.uuid4().hex[:10]
    with lock:
        jobs[job_id] = {"id": job_id, "url": url, "status": "queued", "progress": "", "auto": auto,
                        "title": "", "author": "", "duration": None, "video_id": "", "thumb": False,
                        "watermark": "", "wm_available": None, "file": "", "size": 0, "error": "",
                        "kind": "", "photos": 0, "has_audio": False, "note": ""}
        private[job_id] = {"settings": s}
    fetch_q.put(job_id)
    return job_id


def worker(q, handle):
    """One bad item must never stop the queue: any unexpected error fails that item only (and is logged)."""
    while True:
        job_id = q.get()
        with lock:
            if job_id not in jobs:
                continue  # removed from your list while it waited in the queue
        current.job_id = job_id
        try:
            handle(job_id)
        except Exception as e:  # noqa: BLE001
            log.exception("job %s crashed in %s", job_id, getattr(handle, "__name__", handle))
            update(job_id, status="failed", error=f"Something went wrong with this item. Press Retry.\n{e}", progress="")
        finally:
            current.job_id = None


def fetch_one(job_id):
    with lock:
        if job_id not in jobs:
            return
        url, s = jobs[job_id]["url"], private[job_id]["settings"]
    try:
        wait_engine()
        update(job_id, status="fetching", progress="")
        info, url = fetch_info(url, s)
    except DownloadError as e:
        update(job_id, status="failed", error=str(e), progress="")
        return
    vid = str(info.get("id") or "")
    try:
        INFO_DIR.mkdir(parents=True, exist_ok=True)
        info_path = INFO_DIR / f"{job_id}.json"
        info_path.write_text(json.dumps(info), encoding="utf-8")
    except OSError as e:
        log.warning("could not cache metadata: %s", e)
        info_path = None  # the download step fetches it again
    thumb = fetch_thumbnail(info)
    formats = [f for f in info.get("formats") or [] if isinstance(f, dict)]
    show = info.get("slideshow")
    title = info.get("description") or info.get("title") or ""
    meta = dict(url=url, video_id=vid, kind="slideshow" if show else "video",
                photos=len(show["images"]) if show else 0, has_audio=bool(show and show["audio"]),
                title=title.strip() if isinstance(title, str) else "",
                author=str(info.get("uploader") or info.get("channel") or ""), duration=info.get("duration"),
                thumb=bool(thumb), watermark="clean" if show else watermark_preview(info, s),
                wm_available=any("watermark" in str(f.get("format_note") or "").lower() for f in formats))
    with lock:
        if job_id not in jobs:  # removed from your list while fetching
            if info_path:
                info_path.unlink(missing_ok=True)
            return
        private[job_id].update(info_path=info_path, thumb=thumb, slideshow=show)
        twin = next((j for j in jobs.values() if j["id"] != job_id and vid and j["video_id"] == vid
                     and j["status"] not in ("failed", "duplicate")), None)
        jobs[job_id].update(meta)
        if twin:
            jobs[job_id].update(status="duplicate", error=f"Same video as another item ({twin['author'] or twin['url']})")
        elif jobs[job_id]["auto"]:
            jobs[job_id]["status"] = "queued"
            download_q.put(job_id)
        else:
            jobs[job_id]["status"] = "ready"


def download_one(job_id):
    with lock:
        if job_id not in jobs:
            return
        url, s, info_path = jobs[job_id]["url"], private[job_id]["settings"], private[job_id].get("info_path")
        show = private[job_id].get("slideshow")
    report = lambda **kw: update(job_id, **kw)  # noqa: E731
    try:
        if show:
            folder, note = download_slideshow(show, s, report)
            size = sum(f.stat().st_size for f in folder.iterdir() if f.is_file())
            update(job_id, status="done", file=str(folder), size=size, progress="", note=note)
        else:
            path = download(url, s, report, info_path)
            update(job_id, status="done", file=path, size=Path(path).stat().st_size, progress="")
    except DownloadError as e:
        update(job_id, status="failed", error=str(e), progress="")
    except OSError as e:
        log.warning("job %s: %r", job_id, e)
        update(job_id, status="failed", error=os_error_message(e), progress="")


def start_workers(fetchers=4, downloaders=2):
    # shortcut: fixed pool sizes; make them settings if TikTok starts rate-limiting harder
    for q, handle, n in ((fetch_q, fetch_one, fetchers), (download_q, download_one, downloaders)):
        for k in range(n):
            threading.Thread(target=worker, args=(q, handle), daemon=True, name=f"{handle.__name__}-{k}").start()


def clean_info_dir(max_age=2 * 86400):
    """Metadata left behind by a crashed run."""
    try:
        for f in INFO_DIR.glob("*.json"):
            if time.time() - f.stat().st_mtime > max_age:
                f.unlink(missing_ok=True)
    except OSError:
        pass


class BadRequest(Exception):
    pass


def str_list(body, key, default=None):
    value = body.get(key, default)
    if not isinstance(value, list) or not all(isinstance(i, str) for i in value) or len(value) > 100_000:
        raise BadRequest(f"{key} must be a list of ids")
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "ClipStudio"
    sys_version = ""

    def log_message(self, fmt, *args):
        if os.environ.get("CLIP_STUDIO_DEBUG"):  # request log for troubleshooting the desktop window
            log.info("request: " + fmt, *args)

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def trusted(self):
        global last_seen
        last_seen = time.time()
        # Block other websites (CSRF, DNS rebinding) from driving this local server.
        if self.headers.get("Host") not in (f"{HOST}:{PORT}", f"localhost:{PORT}"):
            return False
        origin = self.headers.get("Origin")
        return origin in (None, f"http://{HOST}:{PORT}", f"http://localhost:{PORT}")

    def guarded(self, handle):
        try:
            handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the window closed mid-answer
        except BadRequest as e:
            self.send(400, {"error": str(e)})
        except Exception:  # noqa: BLE001
            log.exception("%s %s failed", self.command, self.path)
            try:
                self.send(500, {"error": "Something went wrong inside Clip Studio. Details are in the log file."})
            except OSError:
                pass

    def do_GET(self):
        self.guarded(self.get)

    def do_POST(self):
        self.guarded(self.post)

    def get(self):
        if not self.trusted():
            return self.send(403, {"error": "forbidden"})
        path = self.path.split("?")[0]
        if path == "/":
            self.send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path.startswith("/assets/") and path[8:] in ASSETS:
            self.send(200, (HERE / "assets" / path[8:]).read_bytes(), "image/svg+xml")
        elif path == "/api/settings":
            self.send(200, load_settings())
        elif path == "/api/info":
            self.send(200, {"version": VERSION, "platform": PLATFORM, "engine": engine_info(),
                            "ffmpeg": bool(tool_path("ffmpeg")), "data_dir": str(DATA_DIR)})
        elif path == "/api/jobs":
            with lock:
                snapshot = [dict(j) for j in jobs.values()]  # copy: workers keep updating while we send
            self.send(200, snapshot)
        elif path.startswith("/api/thumb/"):
            with lock:
                thumb = private.get(path[11:], {}).get("thumb")
            self.send(200, *thumb) if thumb else self.send(404, {"error": "no thumbnail"})
        else:
            self.send(404, {"error": "not found"})

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise BadRequest("bad Content-Length")
        if length < 0:
            raise BadRequest("bad Content-Length")
        if length > 2_000_000:
            self.close_connection = True
            return self.send(413, {"error": "That's too much text at once. Paste fewer links."})
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw)
        except ValueError:
            raise BadRequest("bad json")
        if not isinstance(body, dict):
            raise BadRequest("body must be a JSON object")
        return body

    def post(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not self.trusted() or ctype != "application/json":
            return self.send(403, {"error": "forbidden"})
        body = self.read_body()
        if body is None:
            return
        path = self.path.split("?")[0]
        if path == "/api/settings":
            s = load_settings()
            old_folder = s["folder"]
            try:
                for key, value in body.items():
                    if key in DEFAULTS:
                        s[key] = check_setting(key, value)
                build_cmd("https://example.com", s)  # reject settings that can't build a command
            except (ValueError, KeyError) as e:
                return self.send(400, {"error": str(e)})
            if s["folder"] != old_folder:
                problem = check_folder(s["folder"])
                if problem:
                    return self.send(400, {"error": problem})
            try:
                save_settings(s)
            except OSError as e:
                log.warning("could not save settings: %r", e)
                return self.send(500, {"error": f"Could not save settings ({e.strerror or e}). "
                                                f"Check that {SETTINGS_FILE.parent} is writable."})
            self.send(200, s)
        elif path == "/api/batch":
            text, auto = body.get("text", ""), body.get("auto", True)
            if not isinstance(text, str) or not isinstance(auto, bool):
                raise BadRequest("text must be text and auto true or false")
            links, duplicates, ignored = extract_links(text)
            s = load_settings()
            added = [new_job(url, auto, s) for url in links]
            self.send(200, {"added": added, "duplicates": duplicates, "ignored": ignored})
        elif path == "/api/download":
            started = []
            with lock:
                for job_id in str_list(body, "ids", []):
                    if jobs.get(job_id, {}).get("status") in ("ready", "duplicate"):  # duplicate: "download anyway"
                        jobs[job_id].update(status="queued", error="")
                        download_q.put(job_id)
                        started.append(job_id)
            self.send(200, {"started": started})
        elif path == "/api/retry":
            job_id = body.get("id")
            if not isinstance(job_id, str):
                raise BadRequest("id must be text")
            retried = False
            with lock:
                job = jobs.get(job_id)
                if job and job["status"] == "failed":  # a second fast click finds it queued: no double run
                    job.update(status="queued", error="", progress="")
                    fetch_q.put(job_id)
                    retried = True
            self.send(200, {"ok": retried})
        elif path == "/api/delete":
            ids = body.get("ids")
            if not isinstance(ids, list):
                return self.send(400, {"error": "ids must be a list"})
            self.send(200, {"removed": remove_jobs([i for i in ids if isinstance(i, str)])})
        elif path == "/api/clear-all":
            self.send(200, {"removed": remove_jobs()})
        elif path == "/api/reveal":
            job_id = body.get("id")
            if not isinstance(job_id, str):
                raise BadRequest("id must be text")
            with lock:
                file = jobs.get(job_id, {}).get("file")
            if not file or not Path(file).exists():
                return self.send(200, {"ok": False, "error": "The file was moved or deleted."})
            problem = reveal(file)
            self.send(200, {"ok": not problem, "error": problem})
        elif path == "/api/open-folder":
            folder = Path(os.path.expanduser(load_settings()["folder"]))
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                return self.send(200, {"ok": False, "error": f"Can't create the save folder: {os_error_message(e)}"})
            problem = open_folder(folder)
            self.send(200, {"ok": not problem, "error": problem, "folder": str(folder)})
        elif path == "/api/engine/retry":
            start_engine(force=engine_info()["state"] in ("failed", "missing"))
            self.send(200, engine_info())
        else:
            self.send(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not WINDOWS  # on Windows SO_REUSEADDR lets a 2nd server steal a port that is in use
    allow_reuse_port = False

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            log.exception("connection error")


def say(text, err=False):
    stream = sys.stderr if err else sys.stdout
    if stream:  # None in a windowed (no console) build
        try:
            print(text, file=stream, flush=True)
        except (OSError, ValueError):
            pass


def watch_stdin():
    """The desktop shell holds our stdin open; EOF means it quit or crashed, so we go too."""
    try:
        fd = sys.stdin.fileno()
        while os.read(fd, 4096):
            pass
    except (OSError, ValueError, AttributeError):
        pass
    log.info("stdin closed: exiting")
    shutdown(0)


def port_number(text):
    n = int(text)
    if not 0 <= n <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 0-65535, not {n}")
    return n


def main(argv=None):
    global PORT
    ap = argparse.ArgumentParser(description="Clip Studio local server")
    ap.add_argument("--port", type=port_number, default=PORT, metavar="N")
    ap.add_argument("--exit-with-stdin", action="store_true", help="exit when stdin closes (desktop shell)")
    ap.add_argument("--exit-when-idle", action="store_true", help="exit after 2 minutes without requests")
    args, _ = ap.parse_known_args(argv)  # ignore OS extras such as macOS -psn_*
    setup_logging()
    try:
        server = Server((HOST, args.port), Handler)
    except OSError as e:
        say(f"Clip Studio could not start: port {args.port} is already in use ({e.strerror or e}). "
            "Close the other Clip Studio, or pass --port with another number.", err=True)
        return 2
    PORT = server.server_address[1]
    log.info("Clip Studio %s starting on port %s (%s, Python %s)", VERSION, PORT, PLATFORM, platform.python_version())
    clean_info_dir()
    start_workers()
    start_engine()
    if args.exit_with_stdin:
        if sys.stdin:
            threading.Thread(target=watch_stdin, daemon=True, name="stdin").start()
        else:
            log.warning("--exit-with-stdin given but there is no stdin")
    if args.exit_when_idle:
        def watchdog():  # the open window polls every few seconds; silence for 2 minutes means it was closed
            while True:
                time.sleep(15)
                with lock:
                    busy = any(j["status"] in ("queued", "fetching", "downloading", "retrying") for j in jobs.values())
                if not busy and time.time() - last_seen > 120:
                    shutdown(0)
        threading.Thread(target=watchdog, daemon=True, name="idle").start()
    say(f"Clip Studio running at http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    shutdown(0)


if __name__ == "__main__":
    sys.exit(main())
