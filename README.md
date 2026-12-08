# Clip Studio

Clip Studio saves TikTok videos and photo slideshows to your computer. Copy a link in TikTok, paste it into
Clip Studio, and press **Download**. It works on macOS, Windows and Linux, and keeps itself up to date.

![Clip Studio with three posts in the list](docs/images/02-list-previews.png)
*Each link becomes a card with its picture, creator, length and status.*

![Clip Studio in light mode](docs/images/06-light-mode.png)
*Clip Studio follows your system's light or dark appearance.*

## Download

Get the latest version from the [Releases page](https://github.com/Raylee0424/clip-studio/releases/latest):

| Your computer | File to download |
| --- | --- |
| Mac with Apple chip (M1 or newer) | `Clip Studio_<version>_aarch64.dmg` |
| Mac with Intel chip | `Clip Studio_<version>_x64.dmg` |
| Windows 10 or 11 | `Clip Studio_<version>_x64-setup.exe` |
| Linux | `Clip Studio_<version>_amd64.AppImage` |

Not sure which Mac you have? Open the Apple menu → **About This Mac** and look at **Chip** or **Processor**.

### Install

- **Mac:** open the `.dmg` and drag **Clip Studio** onto the **Applications** folder. Then open it from
  Applications or Launchpad.
- **Windows:** run the `-setup.exe` file and follow the steps. Clip Studio appears in the Start menu, and on the
  desktop if you leave that option ticked.
- **Linux:** make the `.AppImage` file executable (right-click → Properties → Allow executing, or
  `chmod +x Clip*.AppImage`) and double-click it.

The first time Clip Studio opens, it spends a few seconds getting ready. It needs an internet connection for that.

> **If your computer warns you the first time you open it:** until the app is signed (see
> [RELEASING.md](RELEASING.md#code-signing)), macOS says Apple can't check it for malware and Windows shows
> "Windows protected your PC".
> On a Mac, open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to Clip Studio.
> On Windows, click **More info**, then **Run anyway**.

### Updates

Clip Studio checks for a new version when it starts and every few hours. When one is available it asks
"Install it now?". Click **Install and restart** and it updates itself. On a Mac you can also choose
**Clip Studio → Check for Updates…** from the menu bar.

### Uninstall

- **Mac:** quit Clip Studio and drag it from Applications to the Trash.
- **Windows:** **Settings → Apps → Installed apps → Clip Studio → Uninstall**.
- **Linux:** delete the `.AppImage` file.

Your downloaded videos are never removed. To also remove Clip Studio's settings, delete its data folder:
`~/Library/Application Support/Clip Studio` (Mac), `%APPDATA%\Clip Studio` (Windows) or `~/.config/clip-studio`
(Linux).

## How to use it

1. In TikTok, tap **Share**, then **Copy link**.
2. Paste the link into Clip Studio. You can paste many links at once, even mixed into other text.
3. Press **Download** (or ⌘↵ on a Mac, Ctrl+Enter on Windows and Linux).

Videos are saved to the **Clip Studio** folder inside your **Downloads** folder. Press **Show in Finder** (Mac) or
**Show in folder** on a finished item to see the file, or **Open download folder** at the top.

![Pasting several links into the link box](docs/images/01-paste-links.png)
*Paste one link or a whole block of text. Clip Studio finds every TikTok link in it.*

![Empty list with a short how-to guide](docs/images/09-empty-list.png)
*Before your first download, the list explains the three steps.*

What else it does:

- **Photo slideshows** are saved as a folder of numbered photos in slide order, with the post's sound when TikTok
  provides it. If a photo fails, the item says which ones; **Try again** fetches only those.
- **Previews.** Each link gets a card with its picture, caption, creator, length and whether the saved copy will
  have the TikTok watermark. Choose **Preview first** to check the previews before anything downloads.
- **Repeats** are skipped, even when the same post comes in a different link form.
- **Your list.** Select one, several or all items to remove them, or clear the whole list. Removing an item never
  deletes a file you already saved.
- **Sound only.** In Settings, choose to save just the sound as MP3 or M4A.
- **Clear messages** when something goes wrong: private or deleted posts, no internet connection, a full disk, or a
  download folder that can't be written to. One bad link never stops the others.

![Two cards selected](docs/images/03-select-cards.png)
*Select items to remove several at once.*

![Confirmation before clearing the list](docs/images/04-clear-list-confirm.png)
*Clearing the list asks first. Files you already saved stay in your folder.*

![Settings panel](docs/images/05-settings.png)
*Settings use plain language; technical options are tucked away under Advanced.*

![First-run setup banner](docs/images/08-first-run-setup.png)
*On first launch Clip Studio sets itself up. You can paste links meanwhile.*

![Clip Studio in a narrow window](docs/images/07-narrow-window.png)
*In a narrow window the cards become compact rows.*

### Accessibility

Clip Studio follows your system's light or dark appearance and text size, works with the keyboard alone (Tab,
Enter, Space, Escape), announces progress to screen readers, and supports high-contrast modes and reduced motion.

## Troubleshooting

- **Every download fails.** TikTok changes often. Clip Studio updates its downloader by itself once a day; quit and
  reopen Clip Studio to update it right away.
- **"This post is private" or "needs sign-in".** Open **Settings → Advanced**, choose your browser under **Use my
  browser's sign-in when trying again**, and press **Try again**.
- **Something else went wrong.** The app keeps a log you can attach to a bug report:
  `~/Library/Application Support/Clip Studio/logs/clip-studio.log` (Mac), `%APPDATA%\Clip Studio\logs` (Windows) or
  `~/.config/clip-studio/logs` (Linux).

## For developers

Clip Studio is a small Python server (`app.py`, standard library only) with a single-page interface (`index.html`),
wrapped in a [Tauri 2](https://tauri.app) desktop shell (`src-tauri/`). The shell starts the server on a free local
port, shows its page in a native window, and installs updates. ffmpeg ships inside the app; the
[yt-dlp](https://github.com/yt-dlp/yt-dlp) downloader is fetched on first launch, checked against its published
checksums, and kept up to date in the app's data folder.

### Run from source

Requirements: Python 3.10+, plus `yt-dlp` and `ffmpeg` on your `PATH` (for example `brew install yt-dlp ffmpeg`).

```bash
git clone https://github.com/Raylee0424/clip-studio.git
cd clip-studio
python3 test_app.py
python3 app.py
```

`test_app.py` prints `all checks passed`. Then open http://127.0.0.1:8765 in your browser and stop the server
with Ctrl+C.

| Option | Meaning |
| --- | --- |
| `--port N` | Listen on another port (default 8765) |
| `--exit-with-stdin` | Stop when standard input closes (the desktop shell uses this) |
| `--exit-when-idle` | Stop 2 minutes after the last request when nothing is downloading |
| `CLIP_STUDIO_SETTINGS` | Use another settings file |
| `CLIP_STUDIO_DATA` | Use another data folder (settings, downloader, logs) |
| `CLIP_STUDIO_DEBUG=1` | Log every request to the log file |

### Build the installers

```bash
npm ci
npm run build
```

This builds the installer for the computer you run it on, into `src-tauri/target/release/bundle/`. It needs Node.js
20+ and Rust as well (see [RELEASING.md](RELEASING.md#build-locally)). Releases for all platforms are built by
GitHub Actions; see [RELEASING.md](RELEASING.md) for publishing a version, auto-update, and code signing.

### Tests

```bash
python3 test_app.py
```

Runs offline in a few seconds and covers link parsing, the download queue, the managed downloader install, error
messages, settings, every API endpoint with good and bad input, and Windows and Linux path handling. Two live
checks download real posts into a temporary folder: `python3 check_live.py` and `python3 check_slideshow.py`.

### Project structure

```
app.py              Server: TikTok link handling, downloader management, slideshow downloader, queue, API
index.html          The whole interface (HTML, CSS and JavaScript in one file)
assets/             Logo and app icon (SVG)
src-tauri/          Desktop shell (Rust): starts the server, window, updates, app icons, bundle settings
shell/              Start-up screen shown while the server starts
scripts/build.py    One-command build: freezes the server, fetches ffmpeg, runs the Tauri bundler
.github/workflows/  Release workflow for macOS, Windows and Linux
test_app.py         Offline tests
check_live.py       Live check: real TikTok videos
check_slideshow.py  Live check: real TikTok photo slideshows
docs/images/        Screenshots used in this README
```

## Disclaimer

Clip Studio is not affiliated with TikTok. Only download content you own or have permission to use, and respect
creators' rights.

## License

This project has no license. The code is visible here, but copyright law's default applies: no one may copy,
modify or redistribute it without the author's permission.
