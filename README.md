# Clip Studio

I made Clip Studio because I wanted a simple way to save TikTok videos and photo slideshows without going through
sketchy download sites. You copy a link in TikTok, paste it in, and hit Download. It runs on Mac, Windows and Linux,
and it updates itself.

![Clip Studio with three posts in the list](docs/images/02-list-previews.png)

## Download

Pick the one for your computer. These links always point at the newest version.

| Your computer | Download |
| --- | --- |
| Mac with an Apple chip (M1 or newer) | [Clip-Studio-Mac-Apple-Silicon.dmg](https://github.com/Raylee0424/clip-studio/releases/latest/download/Clip-Studio-Mac-Apple-Silicon.dmg) |
| Mac with an Intel chip | [Clip-Studio-Mac-Intel.dmg](https://github.com/Raylee0424/clip-studio/releases/latest/download/Clip-Studio-Mac-Intel.dmg) |
| Windows 10 or 11 | [Clip-Studio-Windows-Setup.exe](https://github.com/Raylee0424/clip-studio/releases/latest/download/Clip-Studio-Windows-Setup.exe) |
| Linux | [Clip-Studio-Linux.AppImage](https://github.com/Raylee0424/clip-studio/releases/latest/download/Clip-Studio-Linux.AppImage) |

If you don't know which Mac you have, open the Apple menu, choose About This Mac, and look at the line that says
Chip or Processor. Older versions and release notes are on the
[releases page](https://github.com/Raylee0424/clip-studio/releases).

On a Mac, open the .dmg and drag Clip Studio into Applications. On Windows, run the setup file and click through it;
you'll find Clip Studio in the Start menu afterwards (and on your desktop, if you leave that box ticked). On Linux,
make the AppImage executable (right-click, Properties, Allow executing, or `chmod +x Clip-Studio-Linux.AppImage`)
and double-click it.

The very first time it opens, Clip Studio takes a few seconds to set itself up, so you'll need to be online.

### "Apple could not verify..." / "Windows protected your PC"

The app isn't code-signed yet, so your computer will be suspicious of it the first time. That's expected. On a Mac,
go to System Settings > Privacy & Security, scroll down, and click Open Anyway next to Clip Studio. On Windows,
click More info, then Run anyway. You only have to do this once.

### Updates and uninstalling

Clip Studio checks for a new version when it starts and every few hours after that. If there is one, it asks
whether to install it; click Install and restart and you're done. On a Mac you can also check by hand from the menu
bar: Clip Studio > Check for Updates.

To uninstall on a Mac, quit it and drag it from Applications to the Trash. On Windows, go to Settings > Apps >
Installed apps > Clip Studio > Uninstall. On Linux, just delete the AppImage. Anything you downloaded stays where
it is. If you want the settings gone too, delete `~/Library/Application Support/Clip Studio` (Mac),
`%APPDATA%\Clip Studio` (Windows) or `~/.config/clip-studio` (Linux).

## Using it

In TikTok, tap Share and then Copy link. Paste that into Clip Studio and press Download (or ⌘↵ on a Mac, Ctrl+Enter
everywhere else). You can paste a whole pile of links at once, even if they're buried in other text; it picks out
the TikTok ones and skips anything it has already seen, even when the same post shows up as a different kind of
link.

![Pasting several links into the link box](docs/images/01-paste-links.png)

Files go into a Clip Studio folder inside Downloads. Show in Finder (Mac) or Show in folder (Windows and Linux)
on a finished item takes you straight to the file, and there's an Open download folder button at the top.

Some other things it handles:

- Photo slideshows get saved as a folder of numbered photos in slide order, plus the post's sound when TikTok
  provides it. If a photo fails, the item tells you which one, and Try again only fetches the missing ones.
- Every link gets a preview card with the picture, caption, creator, length, and whether your copy will have the
  TikTok watermark. If you'd rather look before anything downloads, switch to Preview first.
- In Settings you can save just the sound, as MP3 or M4A.
- You can select one, a few, or all items and remove them, or clear the whole list. Removing an item never deletes
  a file you already saved.
- When something goes wrong (a private or deleted post, no internet, a full disk, a folder it can't write to) you
  get a plain explanation on that item, and the rest of your list keeps going.

![Settings panel](docs/images/05-settings.png)

It follows your system's light or dark mode and text size, and it works fine with just a keyboard (Tab, Enter,
Space, Escape). It also announces progress to screen readers and respects high-contrast and reduced-motion
settings.

![Clip Studio in light mode](docs/images/06-light-mode.png)

## When something doesn't work

If every download suddenly fails, TikTok probably changed something. Clip Studio updates its downloader once a day
on its own, so quitting and reopening the app usually fixes it right away.

If a post says it's private or needs you to sign in, open Settings > Advanced, pick your browser under "Use my
browser's sign-in when trying again", and press Try again.

For anything else, the log file is the most useful thing to attach to a bug report. It lives at
`~/Library/Application Support/Clip Studio/logs/clip-studio.log` on a Mac, in `%APPDATA%\Clip Studio\logs` on
Windows, and in `~/.config/clip-studio/logs` on Linux.

## For developers

Under the hood it's a small Python server (`app.py`, standard library only) and a single-page interface
(`index.html`), wrapped in a [Tauri 2](https://tauri.app) shell (`src-tauri/`). The shell starts the server on a
free local port, shows its page in a native window, and handles updates. ffmpeg ships inside the app. The
[yt-dlp](https://github.com/yt-dlp/yt-dlp) downloader doesn't: the app fetches it on first launch, checks it
against the published checksums, and keeps it up to date in its data folder.

To run it from source you need Python 3.10 or newer, with `yt-dlp` and `ffmpeg` on your `PATH`
(`brew install yt-dlp ffmpeg` on a Mac).

```bash
git clone https://github.com/Raylee0424/clip-studio.git
cd clip-studio
python3 test_app.py
python3 app.py
```

The tests should print `all checks passed`. Then open http://127.0.0.1:8765 in a browser, and stop the server with
Ctrl+C when you're done. A few options, mostly for the desktop shell and for debugging:

| Option | What it does |
| --- | --- |
| `--port N` | Listen on another port (default 8765) |
| `--exit-with-stdin` | Stop when standard input closes (the desktop shell uses this) |
| `--exit-when-idle` | Stop 2 minutes after the last request when nothing is downloading |
| `CLIP_STUDIO_SETTINGS` | Use another settings file |
| `CLIP_STUDIO_DATA` | Use another data folder (settings, downloader, logs) |
| `CLIP_STUDIO_DEBUG=1` | Log every request to the log file |

`test_app.py` runs offline in a few seconds. It covers link parsing, the download queue, installing the
downloader, error messages, settings, every API endpoint with good and bad input, and Windows and Linux path
handling. `check_live.py` and `check_slideshow.py` download real posts into a temp folder, so they need a
connection.

To build the installer for the machine you're on, you also need Node.js 20+ and Rust:

```bash
npm ci
npm run build
```

It ends up in `src-tauri/target/release/bundle/`. The real releases for all four platforms come from GitHub
Actions when I push a version tag. [RELEASING.md](RELEASING.md) has the details, including code signing.

Where things are:

```
app.py              Server: TikTok link handling, downloader management, slideshow downloader, queue, API
index.html          The whole interface (HTML, CSS and JavaScript in one file)
assets/             Logo and app icon (SVG)
src-tauri/          Desktop shell (Rust): starts the server, window, updates, app icons, bundle settings
shell/              Start-up screen shown while the server starts
scripts/build.py    One-command build: freezes the server, fetches ffmpeg, runs the Tauri bundler
scripts/check_release.py  Checks a release's installers and update feed before it goes public
.github/workflows/  Release workflow for macOS, Windows and Linux
test_app.py         Offline tests
check_live.py       Live check: real TikTok videos
check_slideshow.py  Live check: real TikTok photo slideshows
docs/images/        Screenshots used in this README
```

## The fine print

Clip Studio has nothing to do with TikTok. Please only download stuff you made or have permission to use, and
give creators credit.

There's no license on this project. You can read the code, but by default copyright law means nobody can copy,
change or redistribute it without my permission.
