# Releasing Clip Studio

Clip Studio ships as a desktop app built with [Tauri 2](https://tauri.app). The window shows the page served by the
bundled local server (`app.py`, frozen with PyInstaller). ffmpeg and ffprobe ship inside the app. yt-dlp does not:
the app downloads the official build on first launch and keeps it up to date by itself, so TikTok fixes reach users
without a new Clip Studio release.

| Platform | Installer (stable name, linked from the README) | Auto-update file |
| --- | --- | --- |
| macOS Apple Silicon | `Clip-Studio-Mac-Apple-Silicon.dmg` | `Clip.Studio_aarch64.app.tar.gz` (+ `.sig`) |
| macOS Intel | `Clip-Studio-Mac-Intel.dmg` | `Clip.Studio_x64.app.tar.gz` (+ `.sig`) |
| Windows 10/11 (x64) | `Clip-Studio-Windows-Setup.exe` | `Clip.Studio_<version>_x64-setup.exe` (+ `.sig`) |
| Linux (x64) | `Clip-Studio-Linux.AppImage` | `Clip.Studio_<version>_amd64.AppImage` (+ `.sig`) |

Each release also carries the same installers under Tauri's versioned names. The README links to
`releases/latest/download/<stable name>`, which GitHub always resolves to the newest published release, so the
stable names in `.github/workflows/release.yml` (the `asset` column of the build matrix) must not change.

## How updates reach users

1. Every installed copy checks `https://github.com/Raylee0424/clip-studio/releases/latest/download/latest.json`
   five seconds after launch and every six hours. On macOS the app menu also has **Check for Updates…**.
2. When the version there is newer, the user sees "Clip Studio X is available. Install it now?" One click on
   **Install and restart** downloads the update, checks its signature, installs it and restarts the app.
3. The signature check uses the updater key pair. The public key is in `src-tauri/tauri.conf.json`
   (`plugins.updater.pubkey`). The private key signs each release in CI.

**The updater private key is irreplaceable.** It is at `~/.tauri/clip-studio.key`, with its password in
`~/.tauri/clip-studio.key.password`, and stored as the GitHub secrets `TAURI_SIGNING_PRIVATE_KEY` and
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD`. Back both files up somewhere safe, such as a password manager. If the key
is lost, existing installs can never update again: users would have to download a new installer by hand.

## Publish a new version

1. Make sure the tests pass: `python3 test_app.py`.
2. Bump the version, commit and tag in one step (package.json is the only place the version lives):

   ```bash
   npm version patch
   ```

   Use `minor` or `major` instead of `patch` as fits. This creates a commit and a tag such as `v2.0.1`.
3. Push the commit and the tag:

   ```bash
   git push --follow-tags
   ```

4. The **Release** workflow (`.github/workflows/release.yml`) runs the tests, builds all four installers on GitHub's
   macOS, Windows and Linux machines, and uploads them to a draft release with `latest.json`. Then
   `scripts/check_release.py` downloads every installer and checks that it is there, is not empty, is really a
   DMG / NSIS installer / AppImage, and that `latest.json` has a signed update for every platform. Only then is the
   release published. Installed copies and the README download links see it from that moment.
5. Optional: edit the release notes on GitHub. The text of the release body is shown to users in the update
   dialog, so keep it short and plain.

If a build fails, the release stays a draft and no user sees it. Fix the problem, delete the draft and the tag
(`git push --delete origin v2.0.1`), and tag again.

## Build locally

Requirements: Python 3.10+, Node.js 20+, Rust (`brew install rustup && rustup default stable` on a Mac; on Homebrew,
also put `$(brew --prefix rustup)/bin` on your `PATH`), and on Linux the
[Tauri system packages](https://tauri.app/start/prerequisites/).

```bash
npm ci
npm run build
```

The installers land in `src-tauri/target/release/bundle/`. A local build can only target the machine it runs on;
use the workflow for the other platforms. The build signs update files with `~/.tauri/clip-studio.key` when it
exists.

## Code signing

Builds are unsigned until you add the secrets below in GitHub: **Settings → Secrets and variables → Actions**.
Unsigned builds work, but:

- **macOS** shows "Apple could not verify Clip Studio is free of malware" on first open. Users have to open
  **System Settings → Privacy & Security** and click **Open Anyway**.
- **Windows** SmartScreen shows "Windows protected your PC". Users have to click **More info → Run anyway**.

Auto-update works either way; it has its own signature.

### macOS: Developer ID signing and notarization

You need an [Apple Developer Program](https://developer.apple.com/programs/) membership (USD 99/year).

1. In Xcode or at developer.apple.com, create a **Developer ID Application** certificate. Export it from Keychain
   Access as a `.p12` file with a password.
2. Create an app-specific password at [account.apple.com](https://account.apple.com) → Sign-In and Security.
3. Add these GitHub secrets:

   | Secret | Value |
   | --- | --- |
   | `APPLE_CERTIFICATE` | `base64 -i certificate.p12` output |
   | `APPLE_CERTIFICATE_PASSWORD` | the `.p12` password |
   | `APPLE_SIGNING_IDENTITY` | e.g. `Developer ID Application: Your Name (TEAMID1234)` |
   | `APPLE_ID` | your Apple ID email |
   | `APPLE_PASSWORD` | the app-specific password |
   | `APPLE_TEAM_ID` | your 10-character Team ID |

The workflow then signs the app, the bundled server and ffmpeg with the hardened runtime, notarizes the app, and
staples the ticket, so it opens without warnings.

### Windows: Authenticode signing

You need a code signing certificate. Options, cheapest to most established:

- **Azure Trusted Signing** (about USD 10/month; individuals in the US and Canada, organizations in more countries).
  Builds reputation with SmartScreen quickly. Install
  [trusted-signing-cli](https://github.com/Levminer/trusted-signing-cli) in the workflow and set the secret
  `WINDOWS_SIGN_COMMAND` to `trusted-signing-cli -e https://<region>.codesigning.azure.net -a <account> -c <profile> %1`,
  plus `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` and `AZURE_TENANT_ID` as environment secrets.
- **An OV or EV certificate** from a CA such as SSL.com, DigiCert or Sectigo (USD 200–500/year, on a hardware token
  or cloud HSM). Set `WINDOWS_SIGN_COMMAND` to the CA's signing tool command with `%1` for the file.

`scripts/build.py` passes `WINDOWS_SIGN_COMMAND` to Tauri, which signs the app, the bundled programs and the
installer.

## Third-party components

- **ffmpeg / ffprobe**: macOS builds by [Martin Riedl](https://ffmpeg.martin-riedl.de) (pinned by checksum in
  `scripts/build.py`); Windows and Linux LGPL builds by [BtbN](https://github.com/BtbN/FFmpeg-Builds). The macOS
  builds are GPL. Shipping them as separate programs is common practice, but you must offer their license text and
  source; check this with someone qualified before a wide public launch.
- **yt-dlp**: Unlicense, downloaded at runtime from the official GitHub releases and checked against the
  release's SHA-256 list.
