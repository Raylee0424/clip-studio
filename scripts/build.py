#!/usr/bin/env python3
"""Build Clip Studio installers for the machine this runs on.

    python3 scripts/build.py            # installers in src-tauri/target/release/bundle/
    python3 scripts/build.py --no-bundle  # only prepare src-tauri/binaries/ (used by CI before tauri-action)

Steps: freeze app.py into a single `clip-studio-server` program with PyInstaller, fetch ffmpeg + ffprobe for this
platform (checksum-verified, cached in vendor/), then run `tauri build`. yt-dlp is not bundled: the app downloads
the official build on first launch and keeps it updated, because TikTok changes break old yt-dlp versions often.

Optional environment:
  TAURI_SIGNING_PRIVATE_KEY(_PASSWORD)  updater signing key; read from ~/.tauri/clip-studio.key(.password) if unset
  APPLE_SIGNING_IDENTITY, APPLE_ID, APPLE_PASSWORD, APPLE_TEAM_ID   macOS signing + notarization, read by Tauri (RELEASING.md)
  WINDOWS_SIGN_COMMAND  e.g. 'trusted-signing-cli -e https://... -a acct -c profile %1' (see RELEASING.md)
"""
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "src-tauri" / "binaries"
VENDOR = ROOT / "vendor"
PYINSTALLER = "pyinstaller==6.22.3"

# macOS: static builds by Martin Riedl (signed, notarized), pinned with their published SHA-256.
MAC_FFMPEG = {
    "aarch64-apple-darwin": ("https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1", {
        "ffmpeg": "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1",
        "ffprobe": "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd"}),
    "x86_64-apple-darwin": ("https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1", {
        "ffmpeg": "35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e",
        "ffprobe": "41ca7b7cba7992e33f1da3f1bf54db8ec103a4d387b1bfac3162062e8b1074ad"}),
}
# Windows / Linux: LGPL builds by BtbN, verified against the release's checksums.sha256.
BTBN = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
BTBN_ASSET = {
    "x86_64-pc-windows-msvc": "ffmpeg-master-latest-win64-lgpl.zip",
    "aarch64-pc-windows-msvc": "ffmpeg-master-latest-winarm64-lgpl.zip",
    "x86_64-unknown-linux-gnu": "ffmpeg-master-latest-linux64-lgpl.tar.xz",
    "aarch64-unknown-linux-gnu": "ffmpeg-master-latest-linuxarm64-lgpl.tar.xz",
}


def run(cmd, **kw):
    print("+", " ".join(map(str, cmd)), flush=True)
    subprocess.run(cmd, check=True, **kw)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "clip-studio-build"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def target_triple():
    out = subprocess.run(["rustc", "-vV"], capture_output=True, text=True, check=True).stdout
    return next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("host: "))


def build_python():
    """A Python that has PyInstaller: this one, or a project .venv created on demand."""
    try:
        import PyInstaller  # noqa: F401
        return sys.executable
    except ImportError:
        venv = ROOT / ".venv"
        py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not py.exists():
            run([sys.executable, "-m", "venv", str(venv)])
        run([str(py), "-m", "pip", "install", "-q", PYINSTALLER])
        return str(py)


def freeze_server(triple, exe):
    work = ROOT / "build" / "pyinstaller"
    cmd = [build_python(), "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--name", "clip-studio-server",
           "--distpath", str(work / "dist"), "--workpath", str(work), "--specpath", str(work),
           "--add-data", f"{ROOT / 'index.html'}:.", "--add-data", f"{ROOT / 'assets'}:assets", str(ROOT / "app.py")]
    run(cmd)  # Tauri signs this program with the app's identity and entitlements when it bundles it
    shutil.copy2(work / "dist" / f"clip-studio-server{exe}", BIN / f"clip-studio-server-{triple}{exe}")


def fetch_ffmpeg(triple, exe):
    cache = VENDOR / triple
    cache.mkdir(parents=True, exist_ok=True)
    wanted = {name: cache / f"{name}{exe}" for name in ("ffmpeg", "ffprobe")}
    if not all(p.exists() for p in wanted.values()):
        if triple in MAC_FFMPEG:
            base, sums = MAC_FFMPEG[triple]
            for name in wanted:
                data = fetch(f"{base}/{name}.zip")
                if hashlib.sha256(data).hexdigest() != sums[name]:
                    sys.exit(f"checksum mismatch for {name}.zip")
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    wanted[name].write_bytes(z.read(name))
        elif triple in BTBN_ASSET:
            asset = BTBN_ASSET[triple]
            sums = dict(reversed(line.split()) for line in fetch(BTBN + "checksums.sha256").decode().splitlines() if line.strip())
            data = fetch(BTBN + asset)
            if hashlib.sha256(data).hexdigest() != sums.get(asset):
                sys.exit(f"checksum mismatch for {asset}")
            if asset.endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    for member in z.namelist():
                        name = Path(member).name
                        if Path(member).parent.name == "bin" and Path(name).stem in wanted:
                            wanted[Path(name).stem].write_bytes(z.read(member))
            else:
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as t:
                    for member in t.getmembers():
                        if Path(member.name).parent.name == "bin" and Path(member.name).name in wanted:
                            wanted[Path(member.name).name].write_bytes(t.extractfile(member).read())
        else:
            sys.exit(f"no ffmpeg source for {triple}")
    for name, src in wanted.items():
        if not src.exists():
            sys.exit(f"{name} missing from download")
        dest = BIN / f"{name}-{triple}{exe}"
        shutil.copy2(src, dest)
        dest.chmod(0o755)


def tauri_env():
    env = dict(os.environ)
    key = Path.home() / ".tauri" / "clip-studio.key"
    if "TAURI_SIGNING_PRIVATE_KEY" not in env and key.exists():
        env["TAURI_SIGNING_PRIVATE_KEY"] = key.read_text().strip()
        pw = key.with_name(key.name + ".password")
        env["TAURI_SIGNING_PRIVATE_KEY_PASSWORD"] = pw.read_text().strip() if pw.exists() else ""
    if "TAURI_SIGNING_PRIVATE_KEY" not in env:
        print("warning: no updater signing key; installers build but auto-update files are not signed")
    return env


def tauri_args(triple):
    args = []
    overrides = {}
    if os.name == "nt" and os.environ.get("WINDOWS_SIGN_COMMAND"):
        overrides.setdefault("bundle", {}).setdefault("windows", {})["signCommand"] = os.environ["WINDOWS_SIGN_COMMAND"]
    if sys.platform == "darwin":
        args += ["--bundles", "app,dmg"]
    elif os.name == "nt":
        args += ["--bundles", "nsis"]
    else:
        args += ["--bundles", "appimage"]
    if overrides:
        args += ["--config", json.dumps(overrides)]
    return args


def main():
    triple = target_triple()
    exe = ".exe" if "windows" in triple else ""
    BIN.mkdir(parents=True, exist_ok=True)
    print(f"building for {triple} on {platform.platform()}")
    freeze_server(triple, exe)
    fetch_ffmpeg(triple, exe)
    if "--no-bundle" in sys.argv:
        args = " ".join(a if " " not in a and '"' not in a else "'" + a + "'" for a in tauri_args(triple))
        print("tauri args:", args)
        if os.environ.get("GITHUB_OUTPUT"):  # CI hands these to tauri-action
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"tauri_args={args}\n")
        return
    npx = "npx.cmd" if os.name == "nt" else "npx"
    run([npx, "tauri", "build", *tauri_args(triple)], cwd=ROOT, env=tauri_env())
    print("installers:", ROOT / "src-tauri" / "target" / "release" / "bundle")


if __name__ == "__main__":
    main()
