"""Live check for photo slideshows: downloads each post into a temp folder and checks every slide.
Run: python3 check_slideshow.py [url ...]"""
import subprocess
import sys
import tempfile
from pathlib import Path

import app
from app import DEFAULTS, DownloadError, download_slideshow, fetch_info

SAMPLES = [  # public slideshows (1, 2, 4 and 7 photos, one with a song); replace any that get deleted
    "https://www.tiktok.com/@tiktok/photo/7715596235788307725",
    "https://www.tiktok.com/@tiktok/video/7715589198731939103",
    "https://www.tiktok.com/@espn/video/7716764404611616013",
    "https://www.tiktok.com/@tiktok/video/7704774145829063967",
    "https://www.tiktok.com/@strawbvrriezz/video/7606831942381718797",  # 7 photos + song
]


def size(path):
    """(width, height) via ffprobe, so the check runs on macOS, Windows and Linux."""
    out = subprocess.run([app.tool_path("ffprobe") or "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    try:
        w, h = out.splitlines()[0].split(",")[:2]
        return int(w), int(h)
    except (ValueError, IndexError):
        return None


app.setup_engine()  # installs the managed yt-dlp if none is found
if app.engine_info()["state"] != "ready":
    sys.exit(f"download engine not ready: {app.engine_info()['message']}")


failed = 0
with tempfile.TemporaryDirectory() as d:
    s = {**DEFAULTS, "folder": d}
    for url in sys.argv[1:] or SAMPLES:
        try:
            info, _ = fetch_info(url, s)
            show = info.get("slideshow")
            if not show:
                raise DownloadError("not a slideshow (it's a video)")
            folder, note = download_slideshow(show, s)
            files = sorted(f for f in folder.iterdir() if not f.name.startswith("."))
            photos = [f for f in files if f.stem != "audio"]
            expected = [(i["width"], i["height"]) for i in show["images"]]
            got = [size(f) for f in photos]
            ok = len(photos) == len(expected) and got == expected
            failed += not ok
            print(f"{'OK  ' if ok else 'FAIL'}  {url}\n      folder: {folder.name}/  files: {', '.join(f.name for f in files)}")
            print(f"      sizes {'match' if got == expected else 'DIFFER'} TikTok's originals: {got[:3]}{'...' if len(got) > 3 else ''} {note}")
        except DownloadError as e:
            failed += 1
            print(f"FAIL  {url}\n      {str(e).splitlines()[0]}")
sys.exit(1 if failed else 0)
