"""Offline self-check. Run: python3 test_app.py   (live check against TikTok: python3 check_live.py)
No real network: downloads are faked with local files, monkeypatched urlopen and fake yt-dlp scripts."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# never touch the real user's settings, managed bin or logs
_SANDBOX = tempfile.mkdtemp(prefix="clip-studio-test-")
os.environ["CLIP_STUDIO_DATA"] = str(Path(_SANDBOX, "data"))
os.environ["CLIP_STUDIO_SETTINGS"] = str(Path(_SANDBOX, "data", "settings.json"))
os.environ.pop("CLIP_STUDIO_BIN", None)

from app import (DEFAULTS, DownloadError, attempts, build_cmd, classify, extract_links, normalize_url, resolve_tiktok,
                 verify_media, watermark_preview)
import app

url = "https://www.tiktok.com/@a/video/1"

# command building
cmd = build_cmd(url, DEFAULTS)
assert cmd[-2:] == ["--", url], "URL must come after -- so it can't be read as an option"
assert cmd[cmd.index("--use-extractors") + 1] == "default,-generic", "generic HTML scraper must stay off"
assert "b[format_note!*=?watermarked]/b/b" in cmd
assert "b[format_note*=watermarked]/b[height<=?720]" in build_cmd(url, {**DEFAULTS, "quality": "720", "no_watermark": False})
assert "b[height<=?720][format_note!*=?watermarked]/b[height<=?720]/b" in build_cmd(url, {**DEFAULTS, "quality": "720"})
cmd = build_cmd(url, {**DEFAULTS, "mode": "audio", "audio_format": "m4a"})
assert cmd[cmd.index("-x"):cmd.index("-x") + 3] == ["-x", "--audio-format", "m4a"]

# short links: yt-dlp only knows www.tiktok.com/t/
assert normalize_url("https://tiktok.com/t/ZTRabc/") == "https://www.tiktok.com/t/ZTRabc/"
assert normalize_url("https://m.tiktok.com/t/ZTRabc") == "https://www.tiktok.com/t/ZTRabc"
assert normalize_url("https://vm.tiktok.com/ZMabc/") == "https://vm.tiktok.com/ZMabc/"

# canonical links (no network for non-short links)
assert resolve_tiktok("https://tiktok.com/@a.b/video/123?is_from_webapp=1") == "https://www.tiktok.com/@a.b/video/123"
assert resolve_tiktok("https://m.tiktok.com/v/123.html") == "https://www.tiktok.com/@/video/123"
assert resolve_tiktok("https://www.youtube.com/watch?v=x") == "https://www.youtube.com/watch?v=x"
for page in ["https://www.tiktok.com/?_r=1", "https://newsroom.tiktok.com/en-us/some-blog-post"]:
    try:
        resolve_tiktok(page)
        raise AssertionError(f"accepted non-video page {page}")
    except DownloadError:
        pass

# retries: plain, browser UA, then cookies (only if chosen); URL always last
assert len(attempts(build_cmd(url, DEFAULTS), DEFAULTS)) == 2
runs = attempts(build_cmd(url, DEFAULTS), {**DEFAULTS, "cookies_browser": "chrome"})
assert len(runs) == 3 and "--user-agent" in runs[1] and "--cookies-from-browser" in runs[2]
assert all(r[-2:] == ["--", url] for r in runs)

for bad in ["-o/etc/x", "file:///etc/passwd", "javascript:alert(1)"]:
    try:
        build_cmd(bad, DEFAULTS)
        raise AssertionError(f"accepted {bad}")
    except ValueError:
        pass
for bad in [{"quality": "huge"}, {"extra_args": '"unclosed'}, {"cookies_browser": "--exec"}]:
    try:
        build_cmd(url, {**DEFAULTS, **bad})
        raise AssertionError(f"accepted {bad}")
    except ValueError:
        pass

# error messages (real yt-dlp error lines)
cases = {
    "ERROR: [TikTok] 1: Your IP address is blocked from accessing this post": "unavailable",
    "ERROR: [TikTok] 1: This post may not be comfortable for some audiences. Log in for access": "private",
    "ERROR: [TikTok] 1: Video not available, status code 10216": "private",
    "ERROR: [TikTok] 1: You do not have permission to view this post. Log into an account that has access.": "private",
    "ERROR: [TikTok] 1: Video not available, status code 10101": "unavailable",
    "ERROR: Unsupported URL: https://www.tiktok.com/?_r=1": "unavailable",
    "ERROR: No suitable extractor found for URL https://newsroom.tiktok.com/en-us": "unsupported",
    "ERROR: [TikTok] 1: Unexpected response from webpage request": "broken",
    "ERROR: [TikTok] 1: The requested video is not available in your country": "region",
}
for line, kind in cases.items():
    assert classify(line)[0] == kind, (line, classify(line))
assert resolve_tiktok("https://www.tiktok.com/@a/photo/123") == "https://www.tiktok.com/@a/video/123"

# media check: HTML saved as .mp4 is rejected and deleted; a real mp4 passes
with tempfile.TemporaryDirectory() as d:
    fake = Path(d, "fake.mp4")
    fake.write_text("<!DOCTYPE html><html><body>TikTok blog post</body></html>")
    try:
        verify_media(fake, "video")
        raise AssertionError("accepted HTML")
    except DownloadError as e:
        assert "HTML" in str(e) and not fake.exists()
    if shutil.which("ffmpeg"):
        real = Path(d, "real.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64", "-pix_fmt", "yuv420p", str(real)], check=True)
        verify_media(real, "video")
        try:
            verify_media(real, "audio")
            raise AssertionError("accepted video-only file as audio")
        except DownloadError:
            pass

# batch parsing: messy text, repeats in other URL forms, junk and non-TikTok links
links, dups, ignored = extract_links("""clips: https://www.tiktok.com/@nba/video/111?is_from_webapp=1, (tiktok.com/@nba/video/111).
https://m.tiktok.com/v/111.html https://vm.tiktok.com/ZMabc/ https://vm.tiktok.com/ZMabc
https://www.youtube.com/watch?v=x  just words; www.tiktok.com/@natgeo/video/222""")
assert links == ["https://www.tiktok.com/@nba/video/111?is_from_webapp=1", "https://vm.tiktok.com/ZMabc/",
                 "https://www.tiktok.com/@natgeo/video/222"], links
assert len(dups) == 3 and [i["text"] for i in ignored] == ["https://www.youtube.com/watch?v=x"]
assert extract_links("no links here") == ([], [], [])

# watermark preview from the formats yt-dlp reports
both = {"formats": [{"vcodec": "h264", "format_note": "watermarked"}, {"vcodec": "h264"}, {"vcodec": "none"}]}
clean_only = {"formats": [{"vcodec": "h264"}]}
marked_only = {"formats": [{"vcodec": "h264", "format_note": "Untested, watermarked"}]}
assert watermark_preview(both, DEFAULTS) == "clean"
assert watermark_preview(both, {**DEFAULTS, "no_watermark": False}) == "watermarked"
assert watermark_preview(clean_only, {**DEFAULTS, "no_watermark": False}) == "clean"
assert watermark_preview(marked_only, DEFAULTS) == "watermarked"
assert watermark_preview({"formats": []}, DEFAULTS) == "unknown"
assert watermark_preview(both, {**DEFAULTS, "mode": "audio"}) == "audio"

# slideshow page parsing: slides in order, jpeg mirrors first, music optional
page = """<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{"__DEFAULT_SCOPE__":
{"webapp.video-detail":{"itemInfo":{"itemStruct":{"id":"99","author":{"uniqueId":"me.x"},"music":{"playUrl":"https://a/m.mp3"},
"imagePost":{"images":[{"imageURL":{"urlList":["https://c/1.webp","https://c/1.jpeg?x"]},"imageWidth":1080,"imageHeight":1350},
{"imageURL":{"urlList":["https://c/2.jpeg?x"]},"imageWidth":1080,"imageHeight":1350}]}}}}}}</script></html>"""
show = app.parse_slideshow(page)
assert show["id"] == "99" and show["author"] == "me.x" and show["audio"] == "https://a/m.mp3"
assert [i["urls"][0] for i in show["images"]] == ["https://c/1.jpeg?x", "https://c/2.jpeg?x"]
assert app.parse_slideshow("<html>no data</html>") is None
assert app.parse_slideshow(page.replace('"imagePost"', '"other"')) is None  # a normal video page

# slideshow download: numbered in order, one folder per post, failed slides retried and reported, rerun resumes
if shutil.which("ffmpeg"):
    app.time.sleep = lambda s: None  # skip retry backoff in tests
    with tempfile.TemporaryDirectory() as d:
        img = Path(d, "src.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=32x32", "-frames:v", "1", str(img)], check=True)
        good, bad = img.as_uri(), Path(d, "missing.jpg").as_uri()
        s = {**DEFAULTS, "folder": str(Path(d, "out"))}
        show = {"id": "7", "author": "a b", "audio": "", "images": [{"urls": [good]}, {"urls": [bad]}, {"urls": [bad, good]}]}
        try:
            app.download_slideshow(show, s)
            raise AssertionError("missing slide not reported")
        except DownloadError as e:
            assert "1 of 3 photos failed: #2" in str(e), e
        folder = Path(d, "out", "a_b - slideshow 7")
        assert sorted(f.name for f in folder.iterdir()) == ["01.jpg", "03.jpg"], "no temp/partial files left behind"
        show["images"][1]["urls"] = [good]
        assert app.download_slideshow(show, s) == (folder, "")
        assert sorted(f.name for f in folder.iterdir()) == ["01.jpg", "02.jpg", "03.jpg"]
        assert app.download_slideshow(show, s)[1] == "Already saved earlier"
        # every slide failing in a new folder leaves no empty folder behind
        try:
            app.download_slideshow({**show, "id": "8", "images": [{"urls": [bad]}]}, s)
        except DownloadError:
            pass
        assert not Path(d, "out", "a_b - slideshow 8").exists()

# lineup delete: only the chosen ids go, temp metadata is removed, unknown ids are ignored, clear-all empties it
with tempfile.TemporaryDirectory() as d:
    for i in "abc":
        meta = Path(d, f"{i}.json")
        meta.write_text("{}")
        app.jobs[i] = {"id": i, "status": "done"}
        app.private[i] = {"info_path": meta}
    assert app.remove_jobs(["a", "c", "nope"]) == ["a", "c"]
    assert list(app.jobs) == ["b"] and list(app.private) == ["b"]
    assert not Path(d, "a.json").exists() and Path(d, "b.json").exists()
    assert app.remove_jobs([]) == [] and list(app.jobs) == ["b"]
    assert app.remove_jobs() == ["b"] and app.jobs == {} and app.private == {}
    assert app.remove_jobs() == []  # clearing an empty lineup is fine


# =================== QA regression checks: bad input, no network, engine setup, HTTP, threads ===================
import errno  # noqa: E402
import hashlib  # noqa: E402
import http.client  # noqa: E402
import json  # noqa: E402
import queue  # noqa: E402
import socket  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402

POSIX = not app.WINDOWS
DATA = app.DATA_DIR
app.YTDLP_RELEASE = "http://127.0.0.1:9"  # nothing in this file may reach GitHub
app.setup_logging()
LOG = DATA / "logs" / "clip-studio.log"
real_urlopen, real_tool_path = app.urllib.request.urlopen, app.tool_path


def expect(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


def fake_tool(path, script):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + script)
    path.chmod(0o755)
    return path


def wait_until(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class FakeResp:
    def __init__(self, data=b"", ctype="image/jpeg", fail_after=None):
        self.data, self.ctype, self.fail_after, self.reads = data, ctype, fail_after, 0
        self.headers = http.client.HTTPMessage()
        self.headers["Content-Type"] = ctype

    def read(self, n=-1):
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            raise http.client.IncompleteRead(b"")
        chunk, self.data = (self.data, b"") if n is None or n < 0 else (self.data[:n], self.data[n:])
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# --- human error messages: offline, timeouts, disk full, unwritable folder; no Homebrew advice on Windows/Linux ---
for line, kind in {
    "ERROR: [TikTok] 1: Unable to download webpage: <urlopen error [Errno 8] nodename nor servname provided, or not known>": "network",
    "ERROR: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed>": "network",
    "ERROR: [TikTok] 1: Unable to download webpage: The read operation timed out": "network",
    "ERROR: unable to write data: [Errno 28] No space left on device": "disk",
    "ERROR: unable to open for writing: [Errno 13] Permission denied: '/x/y.mp4.part'": "folder",
    "ERROR: [TikTok] 1: You do not have permission to view this post. Log into an account that has access.": "private",
}.items():
    assert classify(line)[0] == kind, (line, classify(line))
assert not any("brew" in m for _, _, m in app.ERRORS), "error advice must work on every OS"
assert app.os_error_message(OSError(errno.ENOSPC, "No space left on device")) == app.DISK_FULL
assert app.os_error_message(PermissionError(errno.EACCES, "Permission denied", "/x")).startswith(app.NOT_WRITABLE)
assert app.net_error_message(urllib.error.URLError(socket.gaierror(8, "nodename nor servname"))) == app.NO_NET
assert app.net_error_message(urllib.error.URLError(TimeoutError("timed out"))) == app.TIMED_OUT
assert "HTTP 503" in app.net_error_message(urllib.error.HTTPError("u", 503, "x", None, None))

# --- no network: short links, thumbnails and slide downloads fail fast with a clear message, never crash ---
calls = []


def offline(req, timeout=None, **kw):
    calls.append(timeout)
    raise urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided"))


app.urllib.request.urlopen = offline
try:
    e = expect(DownloadError, resolve_tiktok, "https://vm.tiktok.com/ZMabc/")
    assert app.NO_NET in str(e), e
    calls.clear()
    assert app.fetch_thumbnail({"thumbnail": "https://a/0.jpg",
                                "thumbnails": [{"url": f"https://a/{i}.jpg"} for i in range(10)] + [{"x": 1}, "junk"]}) is None
    assert len(calls) <= 3 and all(t and t <= 10 for t in calls), calls  # bounded: no multi-minute stall
    assert app.fetch_file(["https://a/1.jpg"], Path(_SANDBOX, "x"), "image", tries=1) is None
    app.urllib.request.urlopen = lambda req, timeout=None, **kw: (_ for _ in ()).throw(TimeoutError("timed out"))
    assert app.TIMED_OUT in str(expect(DownloadError, resolve_tiktok, "https://vm.tiktok.com/ZMabc/"))
    # truncated body (IncompleteRead is not an OSError) must not kill the worker
    app.urllib.request.urlopen = lambda req, timeout=None, **kw: FakeResp(b"\xff\xd8\xff" + b"x" * 10, fail_after=0)
    assert app.fetch_file(["https://a/1.jpg"], Path(_SANDBOX, "x"), "image", tries=1) is None
    assert app.fetch_thumbnail({"thumbnail": "https://a/0.jpg"}) is None
    # tikwm answering junk
    app.urllib.request.urlopen = lambda req, timeout=None, **kw: FakeResp(b"[1, 2]", "application/json")
    expect(DownloadError, app.tikwm_download, url, DEFAULTS)
    # disk full while writing a slide: clear message, no hidden .part left behind
    jpeg = b"\xff\xd8\xff" + b"0" * 100
    app.urllib.request.urlopen = lambda req, timeout=None, **kw: FakeResp(jpeg)
    real_write = Path.write_bytes
    Path.write_bytes = lambda self, data: (real_write(self, data[:10]), (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))[1]
    try:
        out = Path(_SANDBOX, "full")
        e = expect(DownloadError, app.download_slideshow, {"id": "5", "author": "a", "audio": "", "images": [{"urls": ["https://a/1.jpg"]}]},
                   {**DEFAULTS, "folder": str(out)})
        assert str(e) == app.DISK_FULL, e
        assert not any(out.rglob(".*.part")), list(out.rglob("*"))
    finally:
        Path.write_bytes = real_write
    # a rerun after a crash mid-write cleans the hidden leftovers and fills in the slide
    folder = app.slideshow_folder({"id": "5", "author": "a"}, {**DEFAULTS, "folder": str(out)})
    (folder / ".01.part").write_bytes(b"half")
    assert app.download_slideshow({"id": "5", "author": "a", "audio": "", "images": [{"urls": ["https://a/1.jpg"]}]},
                                  {**DEFAULTS, "folder": str(out)})[1] == ""
    assert sorted(f.name for f in folder.iterdir()) == ["01.jpg"]
finally:
    app.urllib.request.urlopen = real_urlopen

# --- unsafe names from TikTok data: no path escape, no Windows reserved names, no trailing dots, short ---
assert app.safe_name("..") == "tiktok" and app.safe_name(".") == "tiktok" and app.safe_name("") == "tiktok"
assert app.safe_name("con") == "_con" and app.safe_name("LPT1.txt") == "_LPT1.txt" and app.safe_name("console") == "console"
assert app.safe_name("a/b\\c:d*e") == "a_b_c_d_e" and app.safe_name("name.") == "name" and len(app.safe_name("x" * 500)) == 60
assert app.safe_name("名前") == "名前"
base = Path(_SANDBOX, "safe")
f = app.slideshow_folder({"author": "..", "id": "../../etc"}, {**DEFAULTS, "folder": str(base), "subfolder_by_uploader": True})
assert f.resolve().is_relative_to(base.resolve()), f

# --- odd page data doesn't crash the slideshow parser ---
odd = page.replace('"uniqueId":"me.x"', '"uniqueId":123').replace('"https://c/2.jpeg?x"', '5')
show = app.parse_slideshow(odd)
assert show["author"] == "123" and show["images"][1]["urls"] == []
assert app.parse_slideshow(page.replace('"imagePost":{', '"imagePost":{"x":1,').replace('"images":[', '"images":"nope","y":[')) is None

# --- settings: first launch, old/hand-edited files, wrong types, atomic save ---
assert not app.SETTINGS_FILE.exists() and app.load_settings() == DEFAULTS
app.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
for junk in ["not json", "[1, 2]", "null", ""]:
    app.SETTINGS_FILE.write_text(junk)
    assert app.load_settings() == DEFAULTS, junk
app.SETTINGS_FILE.write_bytes(b"\xff\xfe\x00garbage")
assert app.load_settings() == DEFAULTS
app.SETTINGS_FILE.write_text(json.dumps({  # a v1.1 file with bad and extra values
    "quality": "huge", "folder": "~/Clips", "mode": 5, "removed_option": 1, "cookies_browser": None,
    "no_watermark": "yes", "template": "", "audio_format": "m4a", "extra_args": '"unclosed', "thumbnail": True}))
old = app.load_settings()
assert old == {**DEFAULTS, "folder": "~/Clips", "audio_format": "m4a", "thumbnail": True}, old
app.save_settings({**DEFAULTS, "folder": str(Path(_SANDBOX, "🎬 clips"))})
assert app.load_settings()["folder"].endswith("🎬 clips")
assert [p.name for p in app.SETTINGS_FILE.parent.iterdir() if p.name.endswith(".tmp")] == []
for key, value in [("quality", "huge"), ("quality", "0"), ("quality", True), ("mode", 1), ("no_watermark", "true"),
                   ("folder", ""), ("folder", 7), ("template", None), ("cookies_browser", "--exec"), ("extra_args", '"x'),
                   ("folder", "a\0b")]:
    expect(ValueError, app.check_setting, key, value)
assert app.check_setting("quality", 720) == "720" and app.check_setting("folder", "  ~/x  ") == "~/x"
app.SETTINGS_FILE.unlink()

# --- engine waits: jobs added during setup wait, then run or fail with the setup message ---
result = []
app.set_engine(state="installing", message="Setting up")
t = threading.Thread(target=lambda: result.append(expect(Exception, lambda: (_ for _ in ()).throw(ValueError()))
                                                  if False else app.wait_engine(timeout=5)), daemon=True)
t.start()
time.sleep(0.3)
assert t.is_alive(), "job must wait while the engine installs"
app.set_engine(state="ready", message="")
t.join(3)
assert not t.is_alive() and result == [None]
app.set_engine(state="failed", message="No internet: setup failed")
assert "setup failed" in str(expect(DownloadError, app.wait_engine, timeout=1))
app.set_engine(state="installing", message="")
assert "still being set up" in str(expect(DownloadError, app.wait_engine, timeout=0.1))
# the quiet start-up check also makes jobs wait (it is not a failure)
_start = app.start_engine
app.start_engine = lambda force=False: False
app.set_engine(state="checking", message="")
assert "still being set up" in str(expect(DownloadError, app.wait_engine, timeout=0.1))
app.start_engine = _start
# fetch_one with a failed engine fails the job with the engine's message (job is not stuck "queued")
app.set_engine(state="failed", message="Engine broke. Press Retry.")
jid = app.new_job(url, True, DEFAULTS)
app.fetch_one(jid)
assert app.jobs[jid]["status"] == "failed" and app.jobs[jid]["error"] == "Engine broke. Press Retry."
app.remove_jobs()
app.fetch_one("gone")  # removed while waiting in the queue: silently skipped
app.download_one("gone")

# --- Windows / Linux specifics (simulated) ---
saved = (app.WINDOWS, app.MAC)
launched = []
real_launch = app.launch
app.launch = lambda cmd: launched.append(cmd) or ""
try:
    app.WINDOWS, app.MAC = True, False
    os.environ["APPDATA"] = r"C:\Users\me\AppData\Roaming"
    assert str(app.default_data_dir()).endswith("Clip Studio") and "Roaming" in str(app.default_data_dir())
    assert app.managed_ytdlp().name == "yt-dlp.exe" and app.ytdlp_asset() == "yt-dlp.exe"
    assert app.split_args(r'--cookies "C:\Users\me\c.txt" -v') == ["--cookies", r"C:\Users\me\c.txt", "-v"]
    app.reveal(r"C:\Users\me\Downloads\a, b.mp4")
    assert launched[-1] == r'explorer /select,"C:\Users\me\Downloads\a, b.mp4"'
    app.WINDOWS, app.MAC = False, False
    os.environ["XDG_CONFIG_HOME"] = "/tmp/xdg"
    assert app.default_data_dir() == Path("/tmp/xdg/clip-studio")
    os.environ["XDG_CONFIG_HOME"] = "relative/ignored"
    assert app.default_data_dir() == Path.home() / ".config" / "clip-studio"
    real_machine = app.platform.machine
    app.platform.machine = lambda: "aarch64"
    assert app.ytdlp_asset() == "yt-dlp_linux_aarch64"
    app.platform.machine = lambda: "x86_64"
    assert app.ytdlp_asset() == "yt-dlp_linux"
    app.platform.machine = real_machine
    app.reveal("/home/me/a.mp4")
    assert launched[-1] == ["xdg-open", "/home/me"]
    app.WINDOWS, app.MAC = False, True
    assert app.ytdlp_asset() == "yt-dlp_macos"
    assert app.default_data_dir() == Path.home() / "Library" / "Application Support" / "Clip Studio"  # 1.x users keep settings
    app.reveal("/Users/me/a.mp4")
    assert launched[-1] == ["open", "-R", "/Users/me/a.mp4"]
finally:
    app.WINDOWS, app.MAC = saved
    app.launch = real_launch
    os.environ.pop("XDG_CONFIG_HOME", None)
cmd = build_cmd(url, DEFAULTS)
assert "--socket-timeout" in cmd and cmd[cmd.index("--encoding") + 1] == "utf-8"

# --- missing tools: audio mode without ffmpeg, ffprobe missing, yt-dlp vanished ---
app.tool_path = lambda name: None
try:
    assert str(expect(DownloadError, app.download, url, {**DEFAULTS, "mode": "audio", "folder": _SANDBOX})) == app.NO_FFMPEG
    media = Path(_SANDBOX, "m.mp4")
    media.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100)
    app.verify_media(media, "video")  # no ffprobe: skip the stream check, don't crash
    app.set_engine(state="ready")
    assert str(expect(DownloadError, app.popen, ["yt-dlp", "--version"])) == app.NO_YTDLP
    assert wait_until(lambda: app.engine_info()["state"] == "failed"), app.engine_info()  # reinstall tried (offline here)
    assert "internet" in app.engine_info()["message"].lower(), app.engine_info()
finally:
    app.tool_path = real_tool_path
# save folder unusable (a file is in the way): clear message, not "Unexpected error"
blocker = Path(_SANDBOX, "blocker")
blocker.write_text("x")
assert str(expect(DownloadError, app.download, url, {**DEFAULTS, "folder": str(blocker / "sub")})).startswith(app.NOT_WRITABLE)

# --- managed yt-dlp installer: fake release on disk (file:// URLs), checksum, atomic write, offline ---
if POSIX:
    release = Path(_SANDBOX, "release")
    release.mkdir()
    binary = b"#!/bin/sh\necho 2099.01.01\n"
    asset = release / app.ytdlp_asset()
    asset.write_bytes(binary)
    good_sums = f"{'0' * 64}  yt-dlp_other\n{hashlib.sha256(binary).hexdigest()}  {asset.name}\n"
    (release / "SHA2-256SUMS").write_text(good_sums)
    empty_path = Path(_SANDBOX, "emptypath")
    empty_path.mkdir()
    real_path_env = os.environ["PATH"]
    os.environ["CLIP_STUDIO_BIN"] = str(Path(_SANDBOX, "bundled"))  # packaged app: always use the managed copy
    managed = app.managed_ytdlp()
    managed.unlink(missing_ok=True)
    try:
        app.YTDLP_RELEASE = release.as_uri()
        app.set_engine(state="missing", message="", ytdlp_version="")
        app.setup_engine()
        assert app.engine_info() == {"state": "ready", "message": "", "ytdlp_version": "2099.01.01"}, app.engine_info()
        assert managed.is_file() and os.access(managed, os.X_OK) and managed.read_bytes() == binary
        assert sorted(p.name for p in managed.parent.iterdir()) == [".yt-dlp-update-check", "yt-dlp"], "no temp file left"
        assert app.tool_path("yt-dlp") == str(managed), "managed copy comes first"

        def broken(sums, expect_text):
            managed.unlink(missing_ok=True)
            (release / "SHA2-256SUMS").write_text(sums)
            app.set_engine(state="missing", message="", ytdlp_version="")
            app.setup_engine()
            info = app.engine_info()
            assert info["state"] == "failed" and expect_text in info["message"], info
            assert not managed.exists() and not list(managed.parent.glob(".*.download")), list(managed.parent.iterdir())

        os.environ["PATH"] = str(empty_path)  # no yt-dlp anywhere else
        broken(good_sums.replace(hashlib.sha256(binary).hexdigest(), "f" * 64), "checksum mismatch")
        broken("garbage\n", "no checksum")
        app.YTDLP_RELEASE = "http://127.0.0.1:9"
        broken(good_sums, "internet")
        # connection drops mid-download: no partial binary
        app.YTDLP_RELEASE = "https://example.invalid/dl"
        app.urllib.request.urlopen = lambda req, timeout=None, **kw: (
            FakeResp(good_sums.encode(), "text/plain") if req.full_url.endswith("SUMS") else FakeResp(binary * 50000, fail_after=2))
        broken(good_sums, "Could not set up the downloader")
        app.urllib.request.urlopen = real_urlopen
        # install fails but a yt-dlp is on PATH: use it instead of failing
        fake_tool(Path(_SANDBOX, "pathbin", "yt-dlp"), "echo 2001.01.01\n")
        os.environ["PATH"] = str(Path(_SANDBOX, "pathbin"))
        app.set_engine(state="missing")
        app.setup_engine()
        assert app.engine_info()["state"] == "ready" and app.engine_info()["ytdlp_version"] == "2001.01.01", app.engine_info()
        # Retry after a failure (what POST /api/engine/retry does)
        os.environ["PATH"] = str(empty_path)
        app.set_engine(state="failed", message="x")
        app.YTDLP_RELEASE = release.as_uri()
        assert app.start_engine() is False, "a failed engine is not retried without the user's Retry"
        assert app.start_engine(force=True)
        assert wait_until(lambda: app.engine_info()["state"] == "ready"), app.engine_info()
        # daily update: stamp fresh -> no -U; stale -> -U runs
        runs = Path(_SANDBOX, "u-runs")
        fake_tool(managed, f'echo "$@" >> "{runs}"\necho 2099.01.02\n')
        app.maybe_update(managed)
        assert not runs.exists(), "updated less than 24h ago: skipped"
        os.utime(managed.with_name(".yt-dlp-update-check"), (0, 0))
        app.maybe_update(managed)
        assert "-U" in runs.read_text() and app.engine_info()["ytdlp_version"] == "2099.01.02"
    finally:
        os.environ["PATH"] = real_path_env
        os.environ.pop("CLIP_STUDIO_BIN", None)
        app.urllib.request.urlopen = real_urlopen
        app.YTDLP_RELEASE = "http://127.0.0.1:9"
        shutil.rmtree(DATA / "bin", ignore_errors=True)

# --- fake yt-dlp: offline, hang, emoji output, cancel mid-download, timeout ---
if POSIX:
    fake = DATA / "bin" / "yt-dlp"
    count = Path(_SANDBOX, "count")
    try:
        fake_tool(fake, f'echo run >> "{count}"\necho "ERROR: [TikTok] 1: Unable to download webpage: <urlopen error '
                        '[Errno 8] nodename nor servname provided, or not known>" >&2\nexit 1\n')
        e = expect(DownloadError, app.fetch_info, url, DEFAULTS)
        assert str(e).startswith(app.NO_NET) and count.read_text().count("run") == 1, (e, "offline: no pointless retries")
        fake_tool(fake, "sleep 30\n")
        app.FETCH_TIMEOUT, started = 1, time.time()
        assert "took too long" in str(expect(DownloadError, app.fetch_info, url, DEFAULTS))
        assert time.time() - started < 10
        app.FETCH_TIMEOUT = 120
        fake_tool(fake, r"""printf '{"id":"1","title":"\360\237\224\245 caf\351","formats":[{"vcodec":"h264"}]}'""" + "\n")
        info, _ = app.fetch_info(url, DEFAULTS)
        assert info["title"].startswith("🔥 caf"), info  # invalid byte replaced, not a crash
        # delete the job mid-download: yt-dlp is stopped and its .part file removed
        part = Path(_SANDBOX, "dl", "clip.mp4.part")
        part.parent.mkdir()
        fake_tool(fake, f'echo half > "{part}"\necho "PROG  12.5%|{part}"\nsleep 30\n')
        app.jobs["cx"] = {"id": "cx", "status": "downloading"}
        out = []

        def run_cx():
            app.current.job_id = "cx"
            out.append(app.run_ytdlp(["yt-dlp", "--", url], lambda **kw: app.update("cx", **kw)))
        t = threading.Thread(target=run_cx, daemon=True)
        t.start()
        assert wait_until(lambda: app.jobs.get("cx", {}).get("progress") == "12.5%")
        started = time.time()
        app.remove_jobs(["cx"])
        t.join(10)
        assert not t.is_alive() and time.time() - started < 8 and out[0][0] is None
        assert not part.exists(), "partial download left behind"
        # hard timeout on a stalled download
        part.write_text("half")
        app.current.job_id = None
        path, tail = app.run_ytdlp(["yt-dlp", "--", url], lambda **kw: None, timeout=1)
        assert path is None and "timed out" in tail and not part.exists()
        assert not app.running, "no tracked processes left"
    finally:
        app.FETCH_TIMEOUT = 120
        shutil.rmtree(DATA / "bin", ignore_errors=True)

# --- worker never dies; crashes are logged with a traceback ---
q, seen = queue.Queue(), []


def flaky(job_id):
    seen.append(job_id)
    if job_id == "boom":
        raise RuntimeError("kaboom")


for i in ("boom", "fine"):
    app.jobs[i] = {"id": i, "status": "queued", "error": "", "progress": ""}
threading.Thread(target=app.worker, args=(q, flaky), daemon=True).start()
q.put("missing-job")
q.put("boom")
q.put("fine")
assert wait_until(lambda: seen == ["boom", "fine"]), seen
assert app.jobs["boom"]["status"] == "failed" and "kaboom" in app.jobs["boom"]["error"]
assert "Traceback" in LOG.read_text() and "RuntimeError: kaboom" in LOG.read_text()
app.remove_jobs()

# --- huge / messy paste ---
started = time.time()
links, dups, ignored = extract_links(" ".join(f"https://www.tiktok.com/@u/video/{i}" for i in range(600))
                                     + " x" * 400_000 + " a." * 100_000 + " https://youtu.be/x" * 300)
assert len(links) == app.MAX_LINKS and len(ignored) <= 200 and time.time() - started < 10
assert any("Too many" in i["reason"] for i in ignored)
links, _, _ = extract_links("🔥🔥 https://www.tiktok.com/@用户/video/123🔥 \x00 \u202e https://tiktok.com/@a/video/9")
assert links == ["https://www.tiktok.com/@用户/video/123🔥", "https://tiktok.com/@a/video/9"] or len(links) == 2, links

# --- HTTP API: every endpoint, wrong types, empty states, security checks ---
srv = app.Server(("127.0.0.1", 0), app.Handler)
port = srv.server_address[1]
app.PORT = port
threading.Thread(target=srv.serve_forever, daemon=True).start()


def call(method, path, body=None, headers=None, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    h = {"Content-Type": "application/json"} if method == "POST" else {}
    h.update(headers or {})
    c.request(method, path, body=raw if raw is not None else (json.dumps(body).encode() if body is not None else None), headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, data


app.set_engine(state="ready", message="", ytdlp_version="2099.01.01")
status, info = call("GET", "/api/info")
assert status == 200 and info["platform"] in ("mac", "windows", "linux") and info["version"]
assert info["engine"] == {"state": "ready", "message": "", "ytdlp_version": "2099.01.01"} and isinstance(info["ffmpeg"], bool)
assert info["data_dir"] == str(DATA)
assert call("GET", "/")[0] == 200 and call("GET", "/assets/logo.svg")[0] == 200
assert call("GET", "/assets/../app.py")[0] == 404 and call("GET", "/nope")[0] == 404
assert call("GET", "/api/jobs") == (200, [])
assert call("GET", "/api/thumb/none")[0] == 404
# Host / Origin / Content-Type checks use the real port
assert call("GET", "/api/jobs", headers={"Host": "evil.com"})[0] == 403
assert call("GET", "/api/jobs", headers={"Host": "127.0.0.1:8765" if port != 8765 else "127.0.0.1:1"})[0] == 403
assert call("POST", "/api/clear-all", {}, headers={"Origin": "http://evil.com"})[0] == 403
assert call("POST", "/api/clear-all", {}, headers={"Content-Type": "text/plain"})[0] == 403
assert call("POST", "/api/clear-all", {}, headers={"Content-Type": "application/json; charset=utf-8"})[0] == 200
assert call("POST", "/api/clear-all", None, headers={"Origin": f"http://localhost:{port}", "Host": f"localhost:{port}"})[0] == 200
# malformed bodies on every endpoint
endpoints = ["/api/settings", "/api/batch", "/api/download", "/api/retry", "/api/delete", "/api/reveal", "/api/open-folder",
             "/api/engine/retry", "/api/clear-all"]
for ep in endpoints:
    for raw in [b"[]", b"\"text\"", b"nope", b"{bad", b"\xff\xfe", b"123", b"null"]:
        assert call("POST", ep, raw=raw)[0] == 400, (ep, raw)
    assert call("POST", ep, raw=b"{}", headers={"Content-Length": "abc"})[0] == 400
    assert call("POST", ep, raw=b"{}", headers={"Content-Length": "-5"})[0] == 400
    assert call("POST", ep, raw=b"{}", headers={"Content-Length": "3000000"})[0] == 413
for ep, body in [("/api/batch", {"text": 5}), ("/api/batch", {"text": ["x"]}), ("/api/batch", {"text": "x", "auto": "yes"}),
                 ("/api/download", {"ids": "abc"}), ("/api/download", {"ids": [1]}), ("/api/download", {"ids": {"a": 1}}),
                 ("/api/retry", {"id": ["x"]}), ("/api/retry", {"id": {}}), ("/api/retry", {}),
                 ("/api/reveal", {"id": 5}), ("/api/reveal", {}), ("/api/delete", {"ids": "abc"}), ("/api/delete", {}),
                 ("/api/settings", {"quality": "huge"}), ("/api/settings", {"no_watermark": "yes"}),
                 ("/api/settings", {"folder": 5}), ("/api/settings", {"extra_args": '"'}), ("/api/settings", {"mode": None})]:
    status, r = call("POST", ep, body)
    assert status == 400 and r["error"], (ep, body, status, r)
# empty states
assert call("POST", "/api/download", {"ids": []}) == (200, {"started": []})
assert call("POST", "/api/download", {}) == (200, {"started": []})
assert call("POST", "/api/retry", {"id": "nope"}) == (200, {"ok": False})
assert call("POST", "/api/reveal", {"id": "nope"})[1]["ok"] is False
assert call("POST", "/api/delete", {"ids": ["nope", 5]}) == (200, {"removed": []})
assert call("POST", "/api/batch", {"text": ""}) == (200, {"added": [], "duplicates": [], "ignored": []})
assert call("POST", "/api/batch", {"text": "🔥 just emoji ✨ and words"})[1]["added"] == []
# settings: partial save keeps the rest, unknown keys ignored, folder checked only when it changes
dl = Path(_SANDBOX, "downloads 🎬")
status, s = call("POST", "/api/settings", {**DEFAULTS, "folder": str(dl), "junk": 1})
assert status == 200 and dl.is_dir() and "junk" not in s
assert call("POST", "/api/settings", {"mode": "audio"})[1] == {**DEFAULTS, "folder": str(dl), "mode": "audio"}
assert call("GET", "/api/settings")[1]["mode"] == "audio"
status, r = call("POST", "/api/settings", {"folder": str(blocker / "sub")})
assert status == 400 and "folder" in r["error"], r
real_settings = app.SETTINGS_FILE
app.SETTINGS_FILE = blocker / "settings.json"  # settings dir not writable
status, r = call("POST", "/api/settings", {"mode": "video"})
assert status == 500 and "Could not save settings" in r["error"], r
app.SETTINGS_FILE = real_settings
# open-folder / reveal call the OS file manager (stubbed here)
app.launch = lambda cmd: launched.append(cmd) or ""
shutil.rmtree(dl)
status, r = call("POST", "/api/open-folder", {})
assert status == 200 and r["ok"] and dl.is_dir(), "save folder recreated if it was deleted"
app.jobs["j1"] = {"id": "j1", "status": "done", "file": str(dl)}
assert call("POST", "/api/reveal", {"id": "j1"})[1]["ok"] is True
app.jobs["j1"]["file"] = str(dl / "gone.mp4")
assert call("POST", "/api/reveal", {"id": "j1"})[1] == {"ok": False, "error": "The file was moved or deleted."}
app.launch = real_launch
app.remove_jobs()
# retry twice fast: queued once
app.jobs["r1"] = {"id": "r1", "status": "failed", "error": "x", "progress": ""}
app.private["r1"] = {"settings": DEFAULTS}
assert call("POST", "/api/retry", {"id": "r1"}) == (200, {"ok": True})
assert call("POST", "/api/retry", {"id": "r1"}) == (200, {"ok": False})
assert app.fetch_q.qsize() == 1 + 1  # r1 + the job from the engine-wait check above
app.remove_jobs()
# engine retry endpoint
app.set_engine(state="failed", message="offline")
status, r = call("POST", "/api/engine/retry", {})
assert status == 200 and r["state"] in ("missing", "installing", "failed", "ready")
assert wait_until(lambda: not (app._engine_thread and app._engine_thread.is_alive()))
# an internal crash answers 500 JSON and lands in the log
real_load = app.load_settings
app.load_settings = lambda: 1 / 0
status, r = call("GET", "/api/settings")
app.load_settings = real_load
assert status == 500 and "log file" in r["error"] and "ZeroDivisionError" in LOG.read_text()

# --- thread safety: workers mutate jobs while the UI polls ---
errors = []


def mutate(n):
    try:
        for i in range(300):
            jid = app.new_job(f"https://www.tiktok.com/@a/video/{n}{i}", True, DEFAULTS)
            app.update(jid, status="downloading", progress=f"{i}%", extra_key=i)
            if i % 3 == 0:
                app.remove_jobs([jid])
    except Exception as e:  # noqa: BLE001
        errors.append(e)


def poll():
    try:
        for _ in range(60):
            assert call("GET", "/api/jobs")[0] == 200
    except Exception as e:  # noqa: BLE001
        errors.append(e)


threads = [threading.Thread(target=mutate, args=(n,)) for n in range(4)] + [threading.Thread(target=poll) for _ in range(3)]
for t in threads:
    t.start()
for t in threads:
    t.join(60)
assert not errors, errors
app.remove_jobs()
srv.shutdown()
srv.server_close()

# --- CLI: listening line, port in use -> exit 2, --exit-with-stdin exits when the shell goes away ---
env = {**os.environ, "CLIP_STUDIO_YTDLP_RELEASE": "http://127.0.0.1:9", "PYTHONIOENCODING": "utf-8"}
here = Path(__file__).resolve().parent
with socket.socket() as busy:
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    taken = busy.getsockname()[1]
    r = subprocess.run([sys.executable, str(here / "app.py"), "--port", str(taken)], capture_output=True, text=True,
                       timeout=30, env=env)
    assert r.returncode == 2 and "already in use" in r.stderr, (r.returncode, r.stderr)
with socket.socket() as s0:
    s0.bind(("127.0.0.1", 0))
    free = s0.getsockname()[1]
proc = subprocess.Popen([sys.executable, str(here / "app.py"), "--port", str(free), "--exit-with-stdin"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
try:
    assert proc.stdout.readline().strip() == f"Clip Studio running at http://127.0.0.1:{free}"
    c = http.client.HTTPConnection("127.0.0.1", free, timeout=10)
    c.request("GET", "/api/info")
    assert c.getresponse().status == 200
    c.close()
    proc.stdin.close()  # the desktop shell quit or crashed
    assert proc.wait(15) == 0
finally:
    if proc.poll() is None:
        proc.kill()
assert subprocess.run([sys.executable, str(here / "app.py"), "--port", "70000"], capture_output=True, timeout=30,
                      env=env).returncode == 2

shutil.rmtree(_SANDBOX, ignore_errors=True)
print("all checks passed")
