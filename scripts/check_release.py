#!/usr/bin/env python3
"""Check a (draft) GitHub release before it is published: every installer is attached under its stable name, is a
real installer of the right type, and the update feed (latest.json) covers every platform with a signed file.

    python3 scripts/check_release.py v2.0.1 Raylee0424/clip-studio

Needs the GitHub CLI (`gh`) signed in. Exits 1 with a list of problems if anything is wrong.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

# Stable names the README links to (releases/latest/download/<name>), and how to recognize each file type.
INSTALLERS = {
    "Clip-Studio-Mac-Apple-Silicon.dmg": "dmg",
    "Clip-Studio-Mac-Intel.dmg": "dmg",
    "Clip-Studio-Windows-Setup.exe": "exe",
    "Clip-Studio-Linux.AppImage": "appimage",
}
PLATFORMS = ["darwin-aarch64", "darwin-x86_64", "windows-x86_64", "linux-x86_64"]
MIN_SIZE = 5_000_000  # every real installer is tens of MB


def gh(*args):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def kind_of(path):
    data = path.read_bytes()
    if data[-512:-508] == b"koly":  # UDIF disk image trailer
        return "dmg"
    if data[:2] == b"MZ" and b"Nullsoft" in data[:2_000_000]:  # NSIS installer
        return "exe"
    if data[:4] == b"\x7fELF" and data[8:11] == b"AI\x02":  # AppImage type 2
        return "appimage"
    return "unknown"


def main(tag, repo):
    problems = []
    release = json.loads(gh("release", "view", tag, "--repo", repo, "--json", "assets"))
    assets = {a["name"]: a for a in release["assets"]}
    with tempfile.TemporaryDirectory() as d:
        for name, kind in INSTALLERS.items():
            asset = assets.get(name)
            if not asset:
                problems.append(f"{name}: not attached to the release")
                continue
            if asset["size"] < MIN_SIZE:
                problems.append(f"{name}: only {asset['size']} bytes")
                continue
            gh("release", "download", tag, "--repo", repo, "--pattern", name, "--dir", d, "--clobber")
            found = kind_of(Path(d, name))
            if found != kind:
                problems.append(f"{name}: expected a {kind} file, got {found}")
            Path(d, name).unlink()
            print(f"ok  {name}  {asset['size'] / 1e6:.1f} MB")

        if "latest.json" not in assets:
            problems.append("latest.json (update feed) not attached")
        else:
            gh("release", "download", tag, "--repo", repo, "--pattern", "latest.json", "--dir", d, "--clobber")
            feed = json.loads(Path(d, "latest.json").read_text())
            if feed.get("version", "").lstrip("v") != tag.lstrip("v"):
                problems.append(f"latest.json says version {feed.get('version')}, release is {tag}")
            for platform in PLATFORMS:
                entry = feed.get("platforms", {}).get(platform)
                if not entry:
                    problems.append(f"latest.json: no update for {platform}")
                    continue
                file = entry.get("url", "").rsplit("/", 1)[-1].replace("%20", " ")
                if not entry.get("signature"):
                    problems.append(f"latest.json: {platform} update is not signed")
                if file not in assets and file.replace(" ", ".") not in assets:
                    problems.append(f"latest.json: {platform} points at {file}, which is not attached")
            print(f"ok  latest.json  version {feed.get('version')}, {len(feed.get('platforms', {}))} platform entries")

    if problems:
        print("\nRelease is not ready:\n  " + "\n  ".join(problems))
        sys.exit(1)
    print("\nAll installers and the update feed check out.")


if __name__ == "__main__":
    main(*sys.argv[1:3])
