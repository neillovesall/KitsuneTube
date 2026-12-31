<div align="center">

<img src="assets/kitsunetube_icon.png" alt="KitsuneTube Logo" width="128" height="128" />

# KitsuneTube

**A twilight Japanese desktop anime client powered by `ani-cli` (`miruro.cx`) and AniList.**

Stream, discover, organize seasons, and download anime with a built-in native player and zero external setup.

<br />

[![Windows Download](https://img.shields.io/badge/Download-Windows%20(.exe)-F47521?style=for-the-badge&logo=windows&logoColor=white)](../../releases/latest)
[![macOS Build](https://img.shields.io/badge/macOS-Build%20via%20Actions-FF5E7E?style=for-the-badge&logo=apple&logoColor=white)](../../actions)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](#build-from-source)

</div>

---

## Download

| Platform | File | Notes |
| :--- | :--- | :--- |
| **Windows 10 / 11** | [`KitsuneTube.exe`](../../releases/latest) | Standalone executable. No Python, `mpv`, or `VLC` install required. |
| **macOS (Apple Silicon / Intel)** | [`KitsuneTube-macOS.zip`](../../actions) | Download from the **Actions** tab (`Build KitsuneTube (macOS)`) or run `./build_mac.sh` on a Mac. |

> **Windows SmartScreen note:** Because the `.exe` is unsigned, Windows may show *"Windows protected your PC"*. Click **More info** then **Run anyway**.

> **macOS Gatekeeper note:** On first launch, you may need to run `xattr -cr /Applications/KitsuneTube.app` in Terminal.

---

## Features

- **Built-in Native Video Player:** Streams HLS directly inside KitsuneTube using `PySide6 QtMultimedia` and a local `127.0.0.1` MPEG-TS streamer with read-ahead prefetching, AES-128 decryption, segment-based seeking, and synced `.vtt` English subtitles (`CC` badge shows whether captions are available).
- **Twilight Japanese Theme:** Full-window painted Mount Fuji silhouette, glowing moon, Torii gate, 5-tier pagoda, and drifting 5-petal sakura blossoms paired with bundled `Outfit`, `Space Grotesk`, and `Zen Kaku Gothic New` fonts.
- **Discovery & Ranking (via AniList):** Full-bleed Hero Spotlight carousel, **Top 10 This Season** ranked strip, **Airing This Week** 7-day release schedule, genre chips, and **Surprise Me** random anime picker.
- **Franchise & Season Grouping:** Automatically collapses multi-season shows (such as *Kaguya-sama: Love is War*) into a single card with clear season pills (`S1`, `S2`, `S3`, `S4`, `OVA`, `Special`) inside the show page.
- **Named Episodes with Thumbnails:** Fetches real episode titles, TMDB/Crunchyroll thumbnails, air dates, durations, and synopses in digestible 25-episode chunks with instant search.
- **Downloads Organized by Series:** Fast multi-threaded HLS/MP4 downloader with pause, resume, retry, atomic `.part` writes, automatic provider failover, and per-anime **Auto-delete** policies (`Never`, `3 days`, `7 days`, or `30 days`).
- **Network Resilience:** Uses the OS certificate trust store (`truststore`), block-page detection, custom mirror URL, proxy support, DoH diagnostics, and automatic failover across providers/servers.
- **External Player Fallback:** Optional one-click launch in `mpv` or `VLC` right from the player bar.

---

## Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+K` or `/` | Focus search bar |
| `Ctrl+L` | Select search bar text |
| `Ctrl+1` to `Ctrl+6` | Switch sidebar tabs |
| `F5` | Refresh Discover |
| `Esc` | Go back / exit player |
| `Space` | Play / Pause (in player) |
| `Left` / `Right` | Seek `-10s` / `+10s` (in player) |
| `Up` / `Down` | Volume up / down (in player) |
| `F` or double-click video | Toggle fullscreen |
| `M` | Mute / Unmute |
| `?` | Show shortcuts legend |

---

## Build From Source

### Windows
```powershell
python -m pip install -r requirements.txt
pyinstaller --noconfirm --clean --onefile --windowed --name KitsuneTube --icon kitsunetube.ico `
  --add-data "assets;assets" `
  --hidden-import PySide6.QtSvg --hidden-import PySide6.QtMultimedia --hidden-import PySide6.QtMultimediaWidgets `
  --hidden-import truststore --hidden-import PIL.Image --hidden-import Crypto.Cipher.AES `
  main.py
```

### macOS
```bash
chmod +x build_mac.sh && ./build_mac.sh
```

---

## Local Data & Downloads

- **Library, history & image cache:** `%LOCALAPPDATA%\KitsuneTube\`
- **Downloads folder (auto-created):** `~/Videos/KitsuneTube/<Anime Title>/`

---

## Credits & Disclaimer

- Streaming resolution inspired by [`pystardust/ani-cli`](https://github.com/pystardust/ani-cli) (`miruro.cx`).
- Rankings, metadata, franchise relations, and airing schedules powered by [AniList](https://anilist.co/).
- KitsuneTube does not host or distribute any media. It is a personal desktop frontend for publicly available APIs and streams.
