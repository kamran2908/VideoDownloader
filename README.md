# Video Downloader (for the person who builds and shares it)

A modern Windows app (built with CustomTkinter): paste a link (YouTube, Twitter/X, many other sites), see a preview, add it to a queue with a progress bar per video, and find it again in the History tab. Light, dark and system themes.
People who use it install it with a normal Setup.exe. They do NOT need Python, ffmpeg or a terminal.

## What is inside

| Path | What it is |
|---|---|
| `app/video_downloader.py` | The window (CustomTkinter): preview, queue, history, theme |
| `app/core.py` | The engine: runs yt-dlp, picks the best streams, estimates sizes, checks for app updates |
| `app/build_info.py` | Version + repository name. The GitHub build rewrites it automatically; the committed copy is only a placeholder |
| `installer/installer.iss` | Recipe for the Setup.exe (Inno Setup) |
| `.github/workflows/build.yml` | Makes GitHub build the Setup.exe for you, for free |
| `requirements.txt` | Python packages needed to run or build it (`pip install -r requirements.txt`) |
| `build_local.bat` | Alternative: build on your own Windows PC |
| `app/icon.ico` | The app icon (replace it with your own .ico if you like) |
| `USER-GUIDE.md` | Plain-language guide you can give to users |

## Way 1 (recommended): let GitHub build it

1. Create a free account at github.com and make a **new repository** (public is simplest and free).
2. Upload everything in this folder to it. Easiest with **GitHub Desktop**: add the folder, press *Publish repository*. The hidden `.github` folder must be included.
3. In the repository open the **Actions** tab, choose **Build Windows installer**, press **Run workflow**, enter a version (for example `1.0.0`).
4. After a few minutes, open the finished run and download the **VideoDownloader** artifact. It holds `VideoDownloader-Setup.exe` and a portable zip.
5. To publish a proper download page for other people: create a tag instead, for example `v1.0.0` (GitHub Desktop: *Repository > Create tag*, then push). The workflow then creates a **Release** with the files attached. Share that Releases link.

To ship an update, change the code, push, and create a new tag such as `v1.1.0` (use a higher number than before). People install the new Setup.exe over their old version; settings and history are kept.

## Way 2: build on your own PC

Install Python (tick "Add Python to PATH") and optionally Inno Setup 6, then double-click `build_local.bat`.
Without Inno Setup you still get a ready-to-run folder in `dist\VideoDownloader`.

## Try it without building (for you, while developing)

```
pip install -r requirements.txt
pip install yt-dlp
python app\video_downloader.py
```
You also need ffmpeg on your PATH for HD merging and MP3 (`winget install ffmpeg`). The installed app has its own copy.

## In-app updates (like VS Code)

When the app starts it asks GitHub for your newest **Release**. If its version is higher than the installed one,
a banner appears: **Update now / What's new / Later**. "Update now" downloads `VideoDownloader-Setup.exe`,
checks it against the published `.sha256` checksum, installs it quietly, and reopens the app.

What it needs from you:
- The repository must be **public** (the app asks GitHub without logging in).
- Every release must be made by pushing a **tag with a higher number** (`v1.2.0`, then `v1.2.1`, ...).
  The version inside the app comes from the tag, and the repository name from GitHub, automatically.
- The release must contain `VideoDownloader-Setup.exe` and `VideoDownloader-Setup.exe.sha256` (the workflow does this).
- Nothing is ever downloaded from anywhere except `github.com/<your repo>/releases/download/`.
- Anyone who installed the old version (before in-app updates existed) must install this version by hand once;
  from then on updates are one click.

## The look (neo-brutalism) and the motion

The whole design lives at the top of `app/video_downloader.py`, in the block "DESIGN SYSTEM". To restyle the app, change it there:
- **Colours** (`PAPER`, `SURFACE`, `INK`, `YELLOW`, `PINK`, `BLUE`, `MINT`, `CORAL`, `LILAC` ...): each is a `(light, dark)` pair, so both themes follow automatically.
  Colour carries meaning: yellow = selected, pink = main action, blue = working, mint = done / ready, coral = failed, lilac = waiting.
- **Type:** three roles. `display` (Segoe UI Black) for titles, `mono` (Consolas) for labels, data and status, `body` (Segoe UI) for sentences. Use `font(size, weight, kind)`.
- **Building blocks:** `hard_box` (panel with a 3 px outline and a hard offset shadow), `hard_button`, `button`, `entry`, `option_menu`, `BrutalTabs`,
  `StripedBar` (progress bar). Everything is square (radius 0) and spacing follows an 8 px grid.
- **Motion** (all short, ease-out, and always meaningful):
  - `tween()` and `slide_in()` are the two helpers. `hard_button` lifts toward its shadow on hover and sinks into it on press.
  - New queue cards, tab content and the update banner slide in. The queue tab flashes pink when something is added.
  - `StripedBar` eases toward its value and its stripes move while a download runs. The active status chip pulses.
  - `App._tick()` is a single 25 fps loop that drives everything that moves continuously (stripes, pulse, "looking up . . ." dots, the empty-state arrow). It stops when the window closes.
- Rules kept on purpose: no gradients, no blur, no rounded corners, no animation without a reason.

## How it works (so you can change it)

- The first time someone opens the app, a short "Before you start" notice appears. They must tick "I understand" to continue; the choice is saved in `settings.json`. The wording is `NOTICE_TEXT` at the top of `app/video_downloader.py`.

- The app runs `yt-dlp.exe` and `ffmpeg.exe` from its `bin` folder.
- On first start, `yt-dlp.exe` is copied to `%LOCALAPPDATA%\VideoDownloader\`. The app runs `yt-dlp -U` on every start,
  so users get fixes automatically when YouTube or X change. No new Setup.exe is needed for that.
- Settings, the download history (`history.json`) and the theme are saved in the same folder.
- Pasting a link runs a quick lookup (`yt-dlp --dump-single-json`) to get the title, thumbnail and every available quality.
- The app chooses the exact video + audio streams itself: highest resolution, 60 fps preferred, HDR avoided (it looks washed out on normal screens), H.264 + AAC up to 1080p (plays everywhere), VP9 + Opus above that. Those same streams are what the size list shows, so the sizes match what gets downloaded.
- If a download fails, `Job.run` (core.py) automatically retries in other ways: the app's own streams, then yt-dlp's own pick,
  then plain single files, then browser impersonation (only after a 403). It stops early when retrying can't help
  (login needed, private, removed...). Errors are sorted into types (`error_kind`) and explained in plain language.
  **Copy error** on a failed card copies the exact yt-dlp message, the tried steps and the versions, ready to paste to you.
- For X/Twitter the app prefers the plain single-file `http-...` videos (no merging needed) and still uses a 1080p HLS stream when X offers one.
  File names are `title [id]` with the title cut to 90 characters.
- Login-only content: Browser login supports Firefox/Edge/Chrome/Brave, or a `cookies.txt` file (works when Chrome's login can't be read).
- **GIFs** (`core.py`, section "GIFs"): *Save as: GIF* either saves an existing GIF or makes one from a video.
  - Giphy, Tenor and direct `.gif` links are not supported by yt-dlp, so the app reads them itself (`resolve_gif_link`):
    Giphy file addresses follow a fixed pattern (`media.giphy.com/media/<id>/giphy.gif|mp4`); other pages are read through
    their `og:image` / `og:video` / `twitter:player:stream` tags (Tenor works this way). Pages yt-dlp rejects as unsupported get the same treatment.
  - Making a GIF: yt-dlp fetches a small picture-only video, then ffmpeg cuts it (`-ss`, `-t`) and converts it with a per-clip palette
    (`palettegen` + `paletteuse`, never upscaled). Limits: 30 seconds, 320/480/640 px at 10/15/20 fps. These need only the bundled LGPL ffmpeg.
  - The size shown is a rough guess (`estimate_gif_bytes`); the real size depends on the picture.
- Paths of finished files are read from a file yt-dlp writes in UTF-8 (`--print-to-file`), not from its console output, because the console
  can garble special characters (emoji, unusual letters). If a printed path doesn't exist, the app falls back to the newest file in the folder.
- Files are `.mp4` when the streams allow it, otherwise `.mkv` (for example 4K VP9/Opus). VLC plays both.
- YouTube needs a JavaScript runtime for full quality. The installer bundles **Deno** in `bin\deno.exe` and yt-dlp is told where it is.
- Downloads run one at a time. MP3 downloads work in a private temp folder, so they can never delete a video you already saved.
- The Setup.exe installs per user (no admin password needed).

## Things to know before sharing

- **Windows SmartScreen:** because the installer is not code-signed (certificates cost money), Windows shows
  "Windows protected your PC". Users click **More info > Run anyway**. Tell them in advance (see USER-GUIDE.md).
- **Antivirus:** PyInstaller apps are sometimes flagged by mistake. Submitting the file to Microsoft Defender's false-positive form helps.
- **Size:** the installer is large (roughly 100-200 MB) because ffmpeg is included.
- **Rules:** YouTube's and X's terms don't allow downloading without their permission, and copyright law applies.
  Sharing with friends and classmates for personal use is one thing; a public site or heavy promotion can bring
  complaints or takedowns, and you must not charge money or run ads on it. This is general information, not legal advice.
- **ffmpeg license:** the build uses an LGPL version of FFmpeg and ships `THIRD-PARTY-NOTICES.txt`. Keep that file.
- **Not tested on Windows by me:** the engine and the window were tested on Linux with local files. The Windows-specific
  parts (installer, PyInstaller build, SmartScreen behavior, Chrome login on Windows) are written carefully but need
  one real run on your PC before you share.