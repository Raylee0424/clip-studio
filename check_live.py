"""Live check against real TikTok links. Downloads into a temp folder, checks each file, then deletes it.
Run: python3 check_live.py [url ...]   (no args: uses the sample links below)"""
import subprocess
import sys
import tempfile
from pathlib import Path

import app
from app import DEFAULTS, DownloadError, download

SAMPLES = [  # public posts from official accounts; replace any that get deleted
    "https://www.tiktok.com/@nba/video/7716809378073971998",
    "https://www.tiktok.com/@nba/video/7716809983077125390",
    "https://www.tiktok.com/@natgeo/video/7716614411321953549",
    "https://tiktok.com/@pokemonlife22/video/7059698374567611694",  # no www
    "https://m.tiktok.com/v/7059698374567611694.html",               # old mobile link
]


def describe(path):
    """Size plus what ffprobe sees (works on macOS, Windows and Linux)."""
    probe = subprocess.run([app.tool_path("ffprobe") or "ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,width,height:format=format_name,duration", "-of", "compact=p=0:nk=1", path],
                           capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.split()
    return f"{Path(path).stat().st_size:>9,} bytes | {' '.join(probe)}"


app.setup_engine()  # installs the managed yt-dlp if none is found
if app.engine_info()["state"] != "ready":
    sys.exit(f"download engine not ready: {app.engine_info()['message']}")


urls = sys.argv[1:] or SAMPLES
failed = 0
with tempfile.TemporaryDirectory() as d:
    for url in urls:
        try:
            path = download(url, {**DEFAULTS, "folder": d})
            print(f"OK    {url}\n      {describe(path)}")
        except DownloadError as e:
            failed += 1
            print(f"FAIL  {url}\n      {str(e).splitlines()[0]}")
print(f"\n{len(urls) - failed}/{len(urls)} downloaded and verified as real media")
sys.exit(1 if failed else 0)
