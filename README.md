<div align="center">

<img src="assets/kitsunetube_icon.png" alt="KitsuneTube Logo" width="128" height="128" />

# KitsuneTube

**Your own twilight Japanese anime hub. Built to feel like a flagship streaming app, right on your desktop.**

Clean, fast, ad-free interface. Built-in native player. Multi-season grouping. Named episodes with thumbnails. Smart downloads. Zero setup.

<br />

[![Download for Windows](https://img.shields.io/badge/Download-Windows%20(.exe)-F47521?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/neillovesall/KitsuneTube/releases/latest)
[![Download for macOS](https://img.shields.io/badge/Download-macOS%20(.dmg)-FF5E7E?style=for-the-badge&logo=apple&logoColor=white)](https://github.com/neillovesall/KitsuneTube/releases/latest)
[![Powered by ani-cli](https://img.shields.io/badge/Powered%20by-ani--cli-8B5CF6?style=for-the-badge)](https://github.com/pystardust/ani-cli)

</div>

---

## Grab It & Watch

No Python, no terminal commands, no `mpv` or `VLC` install needed. Just download and open.

| Platform | Download | Setup |
| :--- | :--- | :--- |
| **Windows 10 / 11** | **[`KitsuneTube.exe`](https://github.com/neillovesall/KitsuneTube/releases/latest)** | Double-click and start watching. |
| **macOS (Apple Silicon / Intel)** | **[`KitsuneTube-macOS.dmg`](https://github.com/neillovesall/KitsuneTube/releases/latest)** | Open the `.dmg`, drag **KitsuneTube** into **Applications**, and double-click. No Terminal or building required. |

> **First launch notes:**
> - **Windows:** If SmartScreen says *"Windows protected your PC"*, click **More info**, then **Run anyway**.
> - **macOS:** First time only, if macOS says it is from an unidentified developer, **Right-click → Open** (or go to **System Settings → Privacy & Security → Open Anyway**). No Terminal needed.

---

## Why KitsuneTube Hits Different

- **Zero-Setup Built-In Player:** Plays streams natively right inside the app with a local `127.0.0.1` MPEG-TS streamer, read-ahead prefetching, AES-128 decryption, instant segment-based seeking, playback speed control (`0.75x` to `2.0x`), **`Skip +85s`** opening button, synced `.vtt` English captions (with a live `CC: Ready` / `CC: None` badge and steady non-jumping subtitle bar), fullscreen double-click, and auto-next episode.
- **Twilight Japanese Aesthetic:** A full-window animated backdrop with Mount Fuji, a glowing moon, a Torii gate, a 5-tier pagoda, pulsing lantern glows, and drifting 5-petal sakura blossoms, styled with bundled `Outfit`, `Space Grotesk`, and `Zen Kaku Gothic New` fonts.
- **Everything Organized Like a Real Platform:**
  - **Hero Spotlight Carousel** with wide banner art and auto-advance.
  - **Top 10 This Season** ranked strip with `Ranking via AniList` attribution.
  - **Airing This Week** 7-day release schedule with live countdown timers.
  - **Franchise Grouping** that collapses multi-season shows into one card with crisp `S1`, `S2`, `S3`, `S4`, `OVA`, and `Special` switcher pills inside the show page.
  - **Named Episodes with Thumbnails** in clean 25-episode chunks (with search by episode number or title).
  - **Surprise Me** rolls a genuinely random show whenever you cannot decide what to watch.
- **Smart Downloads Organized by Series:** Fast multi-threaded downloading with pause, resume, retry, atomic `.part` writes, automatic provider failover, disk usage tracking, and per-anime **Auto-delete** policies (`Never`, `3 days`, `7 days`, or `30 days`).
- **Built-In Resilience:** Uses Windows/OS root certificates (`truststore`), detects blocked responses, supports custom mirrors and proxies, includes DoH diagnostics, and automatically switches providers if one source fails.
- **Built-In Manga Hub & Reader (via MangaDex):** Browse popular manga, search any title, read English chapters in **Webtoon Scroll** or **Single Page** mode with zoom controls and chapter switching, and download chapters directly as `.cbz` archives.
- **External Player Option:** Prefer `mpv` or `VLC`? One click opens the current stream in your favorite external player.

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

## Where Your Data Lives

- **History, watchlist, settings & image cache:** `%LOCALAPPDATA%\KitsuneTube\`
- **Downloaded anime (auto-created):** `~/Videos/KitsuneTube/<Anime Title>/`

---

## Build From Source (Optional)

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

## Credits & Legal Note

- Stream resolution inspired by [`pystardust/ani-cli`](https://github.com/pystardust/ani-cli).
- Metadata, rankings, relations, and airing schedules provided by [AniList](https://anilist.co/).
- **Disclaimer:** KitsuneTube is a personal open-source desktop client and user interface. It does not host, upload, store, or distribute any copyrighted video or subtitle files. All content is fetched directly by the user from third-party public endpoints. Please support official creators and releases whenever possible.
