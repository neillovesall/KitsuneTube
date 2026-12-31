"""KitsuneTube backend — Miruro client (ani-cli v5.2.4), rich episodes, franchise grouping, weekly schedule, failover, and downloader."""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote, urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Inject OS certificate trust store so legitimate corporate/school TLS roots (e.g. Fortinet) work
try:
    import truststore
    truststore.inject_into_ssl()
    TRUSTSTORE_ACTIVE = True
except Exception:
    TRUSTSTORE_ACTIVE = False

DEFAULT_MIRURO_BASE = "https://miruro.cx"
ANILIST_GQL = "https://graphql.anilist.co"
ANIMESCHEDULE_BASE = "https://animeschedule.net"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "KitsuneTube"
_LEGACY_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AniRoll"
CACHE_DIR = APP_DIR / "images"
DATA_FILE = APP_DIR / "library.json"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Videos" / "KitsuneTube"

APP_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
if not DATA_FILE.exists() and (_LEGACY_DIR / "library.json").exists():
    try:
        shutil.copy2(_LEGACY_DIR / "library.json", DATA_FILE)
    except Exception:
        pass

FORTINET_MARKERS = (
    "fortiguard",
    "fortinet",
    "web filter block",
    "web page blocked",
    "application blocked",
    "high security alert",
    "access to this web page is restricted",
)

WATCHLIST_STATUSES = ("Watching", "Plan to Watch", "Completed", "Dropped")

# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class AnimeInfo:
    id: str
    title: str
    romaji: str = ""
    anilist_id: str = ""
    mal_id: str = ""
    format: str = ""
    status: str = ""
    season: str = ""
    season_year: Optional[int] = None
    score: Optional[int] = None
    popularity: int = 0
    ep_count: int = 0
    sub_count: int = 0
    dub_count: int = 0
    duration: Optional[int] = None
    description: str = ""
    cover_url: str = ""
    banner_url: str = ""
    cover_color: str = "#F47521"
    genres: tuple[str, ...] = ()
    seasons: tuple["AnimeInfo", ...] = ()

    def to_dict(self) -> dict:
        d = asdict(self)
        d["genres"] = list(self.genres)
        d.pop("seasons", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "AnimeInfo":
        valid = {f.name for f in cls.__dataclass_fields__.values()} - {"seasons"}
        clean = {k: v for k, v in d.items() if k in valid}
        if isinstance(clean.get("genres"), list):
            clean["genres"] = tuple(clean["genres"])
        return cls(**clean)


@dataclass
class EpisodeInfo:
    number: str
    title: str = ""
    image_url: str = ""
    air_date: str = ""
    duration_min: int = 0
    description: str = ""


@dataclass
class AiringEntry:
    anime: AnimeInfo
    episode: int
    airing_at: int
    day_index: int  # 0 = today, 1..6 = upcoming days


@dataclass
class StreamOption:
    quality: str
    provider: str
    server: str
    url: str
    referer: str = ""
    origin: str = ""
    hls: bool = True
    audio_url: str = ""
    sub_url: str = ""

    @property
    def sort_key(self) -> int:
        m = re.search(r"(\d+)", self.quality or "")
        return int(m.group(1)) if m else 0

    @property
    def label(self) -> str:
        return f"{self.quality} · {self.provider} / {self.server}"


# ---------------------------------------------------------------------------
# Resilient Networking (Fortinet / TLS / DoH / Proxy / Block-Page Detection)
# ---------------------------------------------------------------------------

class FirewallBlockError(RuntimeError):
    """Raised when a network filter (e.g. FortiGuard) returns a block page."""


def _build_session(proxy: str = "", verify_ssl: bool = True) -> requests.Session:
    s = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=0.45,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "POST"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=32, pool_maxsize=32)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    })
    s.verify = verify_ssl
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    return s


def _detect_block(text: str) -> Optional[str]:
    low = text[:8000].lower()
    if "<title>just a moment" in low:
        return "Cloudflare challenge detected."
    for marker in FORTINET_MARKERS:
        if marker in low:
            return f"Network filter / Fortinet block page detected ('{marker}'). Configure a proxy or alternate mirror in Settings."
    return None


def resolve_doh(hostname: str) -> list[str]:
    """Query Cloudflare / Google DNS-over-HTTPS for diagnostics or fallback."""
    endpoints = [
        f"https://cloudflare-dns.com/dns-query?name={quote(hostname)}&type=A",
        f"https://dns.google/resolve?name={quote(hostname)}&type=A",
    ]
    for ep in endpoints:
        try:
            r = requests.get(ep, headers={"Accept": "application/dns-json", "User-Agent": USER_AGENT}, timeout=5)
            if r.status_code == 200:
                data = r.json()
                ips = [a["data"] for a in data.get("Answer", []) if a.get("type") == 1 and a.get("data")]
                if ips:
                    return ips
        except Exception:
            continue
    return []


# ---------------------------------------------------------------------------
# Storage (history, watchlist w/ statuses, watched eps, recent searches, settings)
# ---------------------------------------------------------------------------

class LibraryStore:
    def __init__(self, path: Path = DATA_FILE):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict = {
            "history": [],
            "watchlist": [],          # [{...anime, "wl_status": "Watching"}]
            "watched_eps": {},        # {key: ["1","2",...]}
            "recent_searches": [],    # [str]
            "downloads": [],
            "settings": {
                "mode": "sub",
                "quality": "best",
                "preferred_provider": "auto",
                "download_dir": str(DEFAULT_DOWNLOAD_DIR),
                "player_path": find_mpv() or find_vlc() or "",
                "player_flags": "",
                "mirror_url": DEFAULT_MIRURO_BASE,
                "proxy_url": "",
                "use_doh": True,
                "verify_ssl": True,
                "grid_density": "normal",
                "sakura_bg": True,
                "dl_threads": 20,
                "auto_advance_hint": True,
                "last_tab": "discover",
                "win_w": 1280,
                "win_h": 820,
            },
        }
        self.load()

    def load(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                for k, v in loaded.items():
                    if k == "settings" and isinstance(v, dict):
                        self.data["settings"].update(v)
                    else:
                        self.data[k] = v
            except Exception:
                pass
        # Migrate legacy mpv_path setting
        st = self.data["settings"]
        if not st.get("player_path"):
            st["player_path"] = st.get("mpv_path") or find_mpv() or find_vlc() or ""

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    @property
    def settings(self) -> dict:
        return self.data["settings"]

    @staticmethod
    def _key(anime: AnimeInfo) -> str:
        return anime.anilist_id or anime.id

    def mark_watched(self, anime: AnimeInfo, episode: str, mode: str) -> None:
        k = self._key(anime)
        ep_s = str(episode)
        hist = [h for h in self.data["history"] if (h["anime"].get("anilist_id") or h["anime"].get("id")) != k]
        hist.insert(0, {
            "anime": anime.to_dict(),
            "episode": ep_s,
            "mode": mode,
            "updated_at": time.time(),
        })
        self.data["history"] = hist[:80]
        we = self.data.setdefault("watched_eps", {})
        cur = set(str(x) for x in we.get(k, []))
        cur.add(ep_s)
        we[k] = sorted(cur, key=lambda x: float(x) if re.match(r"^\d+(\.\d+)?$", x) else 0)
        self.save()

    def toggle_episode_watched(self, anime: AnimeInfo, episode: str) -> bool:
        k = self._key(anime)
        ep_s = str(episode)
        we = self.data.setdefault("watched_eps", {})
        cur = set(str(x) for x in we.get(k, []))
        if ep_s in cur:
            cur.remove(ep_s)
            added = False
        else:
            cur.add(ep_s)
            added = True
        we[k] = sorted(cur, key=lambda x: float(x) if re.match(r"^\d+(\.\d+)?$", x) else 0)
        self.save()
        return added

    def get_watched_episodes(self, anime: AnimeInfo) -> set[str]:
        return set(str(x) for x in self.data.get("watched_eps", {}).get(self._key(anime), []))

    def get_last_episode(self, anime: AnimeInfo) -> Optional[str]:
        k = self._key(anime)
        for h in self.data["history"]:
            if (h["anime"].get("anilist_id") or h["anime"].get("id")) == k:
                return str(h.get("episode", "1"))
        return None

    def get_watchlist_status(self, anime: AnimeInfo) -> Optional[str]:
        k = self._key(anime)
        for a in self.data["watchlist"]:
            if (a.get("anilist_id") or a.get("id")) == k:
                return a.get("wl_status", "Watching")
        return None

    def is_in_watchlist(self, anime: AnimeInfo) -> bool:
        return self.get_watchlist_status(anime) is not None

    def set_watchlist_status(self, anime: AnimeInfo, status: Optional[str]) -> None:
        k = self._key(anime)
        self.data["watchlist"] = [a for a in self.data["watchlist"] if (a.get("anilist_id") or a.get("id")) != k]
        if status:
            d = anime.to_dict()
            d["wl_status"] = status
            self.data["watchlist"].insert(0, d)
        self.save()

    def add_recent_search(self, query: str) -> None:
        q = query.strip()
        if not q:
            return
        rec = [r for r in self.data.get("recent_searches", []) if r.lower() != q.lower()]
        rec.insert(0, q)
        self.data["recent_searches"] = rec[:10]
        self.save()

    def add_download(
        self,
        title: str,
        episode: str,
        mode: str,
        file_path: str,
        sub_path: str = "",
        provider: str = "",
        cover_url: str = "",
        anime_dict: Optional[dict] = None,
    ) -> None:
        # Remove duplicate entry for same file path
        self.data["downloads"] = [d for d in self.data.get("downloads", []) if d.get("path") != file_path]
        self.data["downloads"].insert(0, {
            "title": title,
            "episode": str(episode),
            "mode": mode,
            "path": file_path,
            "sub_path": sub_path,
            "provider": provider,
            "cover_url": cover_url or (anime_dict.get("cover_url", "") if anime_dict else ""),
            "anime": anime_dict or {},
            "created_at": time.time(),
        })
        self.data["downloads"] = self.data["downloads"][:400]
        self.save()

    def get_retention_days(self, anime_title: str) -> int:
        """0 = Never delete; >0 = delete after N days."""
        policies = self.data.setdefault("retention_policies", {})
        return int(policies.get(anime_title, 0))

    def set_retention_days(self, anime_title: str, days: int) -> None:
        policies = self.data.setdefault("retention_policies", {})
        policies[anime_title] = int(days)
        self.save()

    def cleanup_expired_downloads(self) -> tuple[int, int]:
        """Delete episodes older than their anime's retention policy. Returns (removed_count, freed_bytes)."""
        now = time.time()
        kept: list[dict] = []
        removed = 0
        freed = 0
        for d in self.data.get("downloads", []):
            title = d.get("title", "")
            days = self.get_retention_days(title)
            created = float(d.get("created_at", now))
            if days > 0 and (now - created) >= days * 86400:
                for key in ("path", "sub_path"):
                    fp = d.get(key) or ""
                    if fp and Path(fp).exists():
                        try:
                            freed += Path(fp).stat().st_size
                            Path(fp).unlink()
                        except Exception:
                            pass
                removed += 1
                # Remove empty show folder
                vp = d.get("path") or ""
                if vp:
                    parent = Path(vp).parent
                    try:
                        if parent.exists() and not any(parent.iterdir()):
                            parent.rmdir()
                    except Exception:
                        pass
            else:
                kept.append(d)
        if removed:
            self.data["downloads"] = kept
            self.save()
        return removed, freed

    def delete_anime_downloads(self, anime_title: str) -> int:
        kept: list[dict] = []
        removed = 0
        for d in self.data.get("downloads", []):
            if d.get("title") == anime_title:
                for key in ("path", "sub_path"):
                    fp = d.get(key) or ""
                    if fp and Path(fp).exists():
                        try:
                            Path(fp).unlink()
                        except Exception:
                            pass
                vp = d.get("path") or ""
                if vp:
                    parent = Path(vp).parent
                    try:
                        if parent.exists() and not any(parent.iterdir()):
                            parent.rmdir()
                    except Exception:
                        pass
                removed += 1
            else:
                kept.append(d)
        self.data["downloads"] = kept
        self.save()
        return removed

    def is_pinned(self, anime: AnimeInfo) -> bool:
        k = self._key(anime)
        for a in self.data["watchlist"]:
            if (a.get("anilist_id") or a.get("id")) == k:
                return bool(a.get("pinned", False))
        return False

    def toggle_pin(self, anime: AnimeInfo) -> bool:
        k = self._key(anime)
        for a in self.data["watchlist"]:
            if (a.get("anilist_id") or a.get("id")) == k:
                a["pinned"] = not bool(a.get("pinned", False))
                self.save()
                return bool(a["pinned"])
        return False

    def save_resume_pos(self, anime: AnimeInfo, episode: str, pos_ms: int) -> None:
        rm = self.data.setdefault("resume_pos", {})
        rm[f"{self._key(anime)}:{episode}"] = int(pos_ms)
        self.save()

    def get_resume_pos(self, anime: AnimeInfo, episode: str) -> int:
        return int(self.data.get("resume_pos", {}).get(f"{self._key(anime)}:{episode}", 0))

    def mark_all_watched(self, anime: AnimeInfo, episodes: list[str]) -> None:
        k = self._key(anime)
        we = self.data.setdefault("watched_eps", {})
        we[k] = list(episodes)
        self.save()

    def reset_progress(self, anime: AnimeInfo) -> None:
        k = self._key(anime)
        self.data.setdefault("watched_eps", {}).pop(k, None)
        self.data["history"] = [h for h in self.data["history"] if (h["anime"].get("anilist_id") or h["anime"].get("id")) != k]
        self.save()

    def export_backup(self, dest: Path) -> None:
        dest.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    def import_backup(self, src: Path) -> None:
        loaded = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            for k in ("history", "watchlist", "watched_eps", "recent_searches", "downloads"):
                if k in loaded:
                    self.data[k] = loaded[k]
            if isinstance(loaded.get("settings"), dict):
                self.data["settings"].update(loaded["settings"])
            self.save()


# ---------------------------------------------------------------------------
# Tool discovery
# ---------------------------------------------------------------------------

def find_mpv() -> Optional[str]:
    for c in (
        shutil.which("mpv.exe"),
        shutil.which("mpv"),
        str(Path.home() / "scoop" / "apps" / "mpv" / "current" / "mpv.exe"),
        r"C:\Program Files\mpv\mpv.exe",
        r"C:\Program Files (x86)\mpv\mpv.exe",
    ):
        if c and Path(c).exists():
            return c
    return None


def find_vlc() -> Optional[str]:
    for c in (
        shutil.which("vlc.exe"),
        shutil.which("vlc"),
        r"C:\Program Files\VideoLAN\VLC\vlc.exe",
        r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe",
    ):
        if c and Path(c).exists():
            return c
    return None


def find_ffmpeg() -> Optional[str]:
    for name in ("ffmpeg.exe", "ffmpeg"):
        p = shutil.which(name)
        if p:
            return p
    scoop_ff = Path.home() / "scoop" / "apps" / "ffmpeg" / "current" / "bin" / "ffmpeg.exe"
    return str(scoop_ff) if scoop_ff.exists() else None


def sanitize_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" ._") or "anime"


def clear_image_cache() -> int:
    count = 0
    if CACHE_DIR.exists():
        for f in CACHE_DIR.iterdir():
            if f.is_file():
                try:
                    f.unlink()
                    count += 1
                except Exception:
                    pass
    return count


def _franchise_key(anime: AnimeInfo) -> str:
    """Normalize a show title down to its base franchise name so multi-season shows group together."""
    t = (anime.title or anime.romaji or "").lower()
    # Strip common sequel/season/extra suffixes
    t = re.sub(r"[:–—\-].*$", "", t)
    t = re.sub(r"\s*[\(\[].*?[\)\]]\s*", " ", t)
    t = re.sub(r"\b(season|part|cour|s\d+|ova|ona|special|movie|mini anime|the movie|final|shippuden|recap)\b.*$", "", t, flags=re.I)
    t = re.sub(r"\b(\d+(?:st|nd|rd|th)|ii+|iv|v)\s*$", "", t, flags=re.I)
    # Strip Japanese subtitle variants for known patterns like "kaguya-sama wa kokurasetai"
    if anime.romaji:
        rl = anime.romaji.lower()
        if "kaguya-sama" in rl:
            return "kaguya-sama"
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return t or (anime.anilist_id or anime.id)


def group_franchises(items: list[AnimeInfo]) -> list[AnimeInfo]:
    """Collapse multiple seasons/OVAs/movies of the same franchise into one card with `.seasons` attached."""
    buckets: dict[str, list[AnimeInfo]] = {}
    order: list[str] = []
    for it in items:
        key = _franchise_key(it)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(it)

    fmt_rank = {"TV": 0, "TV_SHORT": 1, "MOVIE": 2, "OVA": 3, "ONA": 4, "SPECIAL": 5}
    out: list[AnimeInfo] = []
    for key in order:
        grp = buckets[key]
        if len(grp) == 1:
            out.append(grp[0])
            continue
        # Pick the primary TV season (earliest year, highest popularity) as the representative card
        sorted_grp = sorted(grp, key=lambda a: (fmt_rank.get(a.format, 9), a.season_year or 9999, -a.popularity))
        primary = sorted_grp[0]
        # Attach all seasons onto a copy so we don't mutate cached objects
        rep = AnimeInfo(**{**primary.__dict__, "seasons": tuple(sorted_grp)})
        out.append(rep)
    return out


# ---------------------------------------------------------------------------
# JS-literal extractor helpers (for SvelteKit inline data on miruro.cx)
# ---------------------------------------------------------------------------

def _extract_balanced(text: str, start: int, open_ch: str, close_ch: str) -> str:
    depth = 0
    in_str: Optional[str] = None
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'"):
                in_str = ch
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return ""


def _split_top_level_objects(array_literal: str) -> list[str]:
    if not array_literal or array_literal[0] != "[":
        return []
    objs = []
    depth = 0
    in_str: Optional[str] = None
    esc = False
    obj_start = -1
    for i, ch in enumerate(array_literal):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ('"', "'"):
                in_str = ch
            elif ch == "{":
                if depth == 0:
                    obj_start = i
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and obj_start != -1:
                    objs.append(array_literal[obj_start : i + 1])
                    obj_start = -1
    return objs


def _js_str(obj: str, key: str) -> str:
    m = re.search(rf'(?:^|[,{{])\s*{re.escape(key)}\s*:\s*"((?:\\.|[^"\\])*)"', obj)
    if not m:
        return ""
    raw = m.group(1)
    try:
        return json.loads(f'"{raw}"')
    except Exception:
        return raw.replace(r"\n", "\n").replace(r'\"', '"')


def _js_int(obj: str, key: str) -> Optional[int]:
    m = re.search(rf'(?:^|[,{{])\s*{re.escape(key)}\s*:\s*(\d+)', obj)
    return int(m.group(1)) if m else None


def _js_array_after(text: str, marker: str, start: int = 0) -> str:
    idx = text.find(marker, start)
    if idx == -1:
        return ""
    bracket = idx + len(marker) - 1
    return _extract_balanced(text, bracket, "[", "]") if text[bracket] == "[" else ""


def _js_obj_after(text: str, marker: str, start: int = 0) -> str:
    idx = text.find(marker, start)
    if idx == -1:
        return ""
    brace = idx + len(marker) - 1
    return _extract_balanced(text, brace, "{", "}") if text[brace] == "{" else ""


def _clean_html_text(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------------------
# Miruro Client (with AniList metadata fallback & Fortinet block detection)
# ---------------------------------------------------------------------------

class MiruroClient:
    def __init__(self, settings: Optional[dict] = None) -> None:
        self.settings = settings or {}
        self._rebuild_session()

    def _rebuild_session(self) -> None:
        proxy = (self.settings.get("proxy_url") or "").strip()
        verify = bool(self.settings.get("verify_ssl", True))
        self.session = _build_session(proxy=proxy, verify_ssl=verify)

    def update_settings(self, settings: dict) -> None:
        self.settings = settings
        self._rebuild_session()

    @property
    def base_url(self) -> str:
        return (self.settings.get("mirror_url") or DEFAULT_MIRURO_BASE).rstrip("/")

    def _get(self, url: str, params: dict | None = None, headers: dict | None = None, timeout: int = 12) -> str:
        last_err: Optional[Exception] = None
        for attempt in range(2):
            try:
                r = self.session.get(url, params=params, headers=headers, timeout=timeout)
                r.encoding = "utf-8"
                block = _detect_block(r.text)
                if block:
                    raise FirewallBlockError(block)
                r.raise_for_status()
                return r.text
            except FirewallBlockError:
                raise
            except Exception as exc:
                last_err = exc
                time.sleep(0.35 * (attempt + 1) + random.uniform(0, 0.2))
        raise RuntimeError(str(last_err))

    def diagnostics(self) -> dict:
        host = urlparse(self.base_url).hostname or "miruro.cx"
        res = {
            "truststore": TRUSTSTORE_ACTIVE,
            "mirror": self.base_url,
            "dns_ip": "",
            "doh_ips": [],
            "miruro_ok": False,
            "miruro_status": "",
            "anilist_ok": False,
        }
        try:
            res["dns_ip"] = socket.gethostbyname(host)
        except Exception as e:
            res["dns_ip"] = f"FAIL: {e}"
        if self.settings.get("use_doh", True):
            res["doh_ips"] = resolve_doh(host)
        try:
            r = self.session.get(f"{self.base_url}/search?q=frieren", timeout=8)
            blk = _detect_block(r.text)
            res["miruro_ok"] = r.status_code == 200 and not blk
            res["miruro_status"] = blk or f"HTTP {r.status_code}"
        except Exception as e:
            res["miruro_status"] = str(e)
        try:
            r2 = self.session.get("https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/bx154587-qQTzQnEJJ3oB.jpg",
                                  headers={"Referer": "https://anilist.co/"}, timeout=8)
            res["anilist_ok"] = r2.status_code == 200
        except Exception:
            res["anilist_ok"] = False
        return res

    def _parse_item(self, obj: str) -> Optional[AnimeInfo]:
        anime_id = _js_str(obj, "id")
        if not anime_id:
            return None
        title_obj = _js_obj_after(obj, "title:{")
        english = _js_str(title_obj, "english")
        romaji = _js_str(title_obj, "romaji")
        title = english or romaji or anime_id

        ext_obj = _js_obj_after(obj, "external_ids:{")
        m_al = re.search(r'anilist:\["(\d+)"', ext_obj)
        m_mal = re.search(r'mal:\["(\d+)"', ext_obj)

        ep_counts_obj = _js_obj_after(obj, "episode_counts:{")
        ep_count = _js_int(obj, "episode_count") or 0
        sub_count = _js_int(ep_counts_obj, "sub") or ep_count
        dub_count = _js_int(ep_counts_obj, "dub") or 0

        genres_arr = _js_array_after(obj, "genres:[")
        genres = tuple(re.findall(r'"([^"]+)"', genres_arr))

        cover = _js_str(obj, "cover_url")
        banner = _js_str(obj, "banner_url")
        if cover.startswith("//"):
            cover = "https:" + cover
        if banner.startswith("//"):
            banner = "https:" + banner

        return AnimeInfo(
            id=anime_id,
            title=title,
            romaji=romaji,
            anilist_id=m_al.group(1) if m_al else "",
            mal_id=m_mal.group(1) if m_mal else "",
            format=_js_str(obj, "format"),
            status=_js_str(obj, "status"),
            season=_js_str(obj, "season"),
            season_year=_js_int(obj, "season_year"),
            score=_js_int(obj, "average_score"),
            popularity=_js_int(obj, "popularity") or 0,
            ep_count=ep_count,
            sub_count=sub_count,
            dub_count=dub_count,
            duration=_js_int(obj, "episode_duration_minutes"),
            description=_clean_html_text(_js_str(obj, "description")),
            cover_url=cover,
            banner_url=banner,
            cover_color=_js_str(obj, "cover_color") or "#F47521",
            genres=genres,
        )

    def browse(
        self,
        query: str = "",
        sort: str = "POPULARITY_DESC",
        fmt: str = "",
        status: str = "",
        year: str = "",
        page: int = 1,
        genre: str = "",
    ) -> list[AnimeInfo]:
        # Only use miruro.cx/search directly when we have a text query (miruro rejects AniList sort/filter params with HTTP 400)
        if query.strip() and not fmt and not status and not year and not genre and page == 1:
            try:
                html = self._get(f"{self.base_url}/search", params={"q": query.strip()})
                arr = _js_array_after(html, "items:[")
                results: list[AnimeInfo] = []
                seen: set[str] = set()
                for obj in _split_top_level_objects(arr):
                    info = self._parse_item(obj)
                    if info and info.id not in seen:
                        seen.add(info.id)
                        results.append(info)
                if results:
                    return results
            except FirewallBlockError:
                raise
            except Exception:
                pass

        # Use AniList public GraphQL for rich Discover sorting, filtering, pagination, and fallback
        return self._anilist_browse(query=query, sort=sort, fmt=fmt, status=status, year=year, page=page, genre=genre)

    def _anilist_browse(
        self, query: str = "", sort: str = "POPULARITY_DESC", fmt: str = "", status: str = "", year: str = "", page: int = 1, genre: str = ""
    ) -> list[AnimeInfo]:
        gql = """
        query ($page: Int, $search: String, $sort: [MediaSort], $format: MediaFormat, $status: MediaStatus, $seasonYear: Int, $genre: String) {
          Page(page: $page, perPage: 24) {
            media(type: ANIME, search: $search, sort: $sort, format: $format, status: $status, seasonYear: $seasonYear, genre: $genre, isAdult: false) {
              id idMal title { english romaji } format status season seasonYear averageScore popularity episodes duration description
              coverImage { extraLarge large color } bannerImage genres
            }
          }
        }
        """
        vars_d: dict = {"page": page, "sort": [sort or "POPULARITY_DESC"]}
        if query.strip():
            vars_d["search"] = query.strip()
        if fmt:
            vars_d["format"] = fmt
        if status:
            vars_d["status"] = status
        if year and year.isdigit():
            vars_d["seasonYear"] = int(year)
        if genre:
            vars_d["genre"] = genre
        r = self.session.post(ANILIST_GQL, json={"query": gql, "variables": vars_d}, timeout=12)
        r.raise_for_status()
        media = r.json().get("data", {}).get("Page", {}).get("media", [])
        out: list[AnimeInfo] = []
        for m in media:
            t = m.get("title") or {}
            ci = m.get("coverImage") or {}
            out.append(AnimeInfo(
                id=f"al:{m['id']}",
                title=t.get("english") or t.get("romaji") or f"Anime {m['id']}",
                romaji=t.get("romaji") or "",
                anilist_id=str(m["id"]),
                mal_id=str(m.get("idMal") or ""),
                format=m.get("format") or "",
                status=m.get("status") or "",
                season=m.get("season") or "",
                season_year=m.get("seasonYear"),
                score=m.get("averageScore"),
                popularity=m.get("popularity") or 0,
                ep_count=m.get("episodes") or 0,
                sub_count=m.get("episodes") or 0,
                duration=m.get("duration"),
                description=_clean_html_text(m.get("description") or ""),
                cover_url=ci.get("extraLarge") or ci.get("large") or "",
                banner_url=m.get("bannerImage") or "",
                cover_color=ci.get("color") or "#F47521",
                genres=tuple(m.get("genres") or ()),
            ))
        return out

    def search(self, query: str) -> list[AnimeInfo]:
        return self.browse(query=query)

    def trending(self) -> list[AnimeInfo]:
        return self.browse(sort="TRENDING_DESC")

    def random_anime(self) -> AnimeInfo:
        """Pick a genuinely random popular anime from a random AniList page (1-25)."""
        pg = random.randint(1, 25)
        items = self._anilist_browse(sort="POPULARITY_DESC", page=pg)
        if not items:
            items = self._anilist_browse(sort="TRENDING_DESC", page=1)
        if not items:
            raise RuntimeError("Could not load a random anime.")
        return random.choice(items)

    def resolve_id(self, anime: AnimeInfo) -> str:
        if anime.id and not anime.id.startswith("al:"):
            return anime.id
        queries = [anime.title]
        if anime.romaji and anime.romaji != anime.title:
            queries.append(anime.romaji)
        stripped = re.sub(r"\s*(Season|Part|Cour)\s*\d+.*$", "", anime.title, flags=re.I).strip()
        if stripped and stripped not in queries:
            queries.append(stripped)
        for q in queries:
            try:
                html = self._get(f"{self.base_url}/search", params={"q": q})
                arr = _js_array_after(html, "items:[")
                items = [i for o in _split_top_level_objects(arr) if (i := self._parse_item(o))]
            except FirewallBlockError:
                raise
            except Exception:
                continue
            for r in items:
                if anime.anilist_id and r.anilist_id == anime.anilist_id:
                    anime.id = r.id
                    return r.id
            for r in items:
                if r.title.lower() == anime.title.lower():
                    anime.id = r.id
                    return r.id
            if items and q == anime.title:
                anime.id = items[0].id
                return items[0].id
        raise RuntimeError(f"Could not resolve '{anime.title}' on {self.base_url}")

    def get_episodes(self, anime_id: str) -> list[str]:
        html = self._get(f"{self.base_url}/watch/{quote(anime_id)}/x", params={"ep": "1"})
        raw_nums = re.findall(r"(?:[,{;]number:|\.number=)(\d+(?:\.\d+)?)", html)
        nums = sorted({float(n) for n in raw_nums})
        return [str(int(n)) if n.is_integer() else str(n) for n in nums]

    def get_episodes_rich(self, anime_id: str, anilist_id: str = "") -> list[EpisodeInfo]:
        """Parse full episode metadata (number, title, TMDB thumbnail, airDate, duration, description) from miruro.cx."""
        html = self._get(f"{self.base_url}/watch/{quote(anime_id)}/x", params={"ep": "1"})
        ep_map: dict[float, EpisodeInfo] = {}

        # Match every inline/hoisted episode object containing id + number + title
        for m in re.finditer(r'\{id:"([^"]+)",number:(\d+(?:\.\d+)?),title:', html):
            start = m.start()
            obj = _extract_balanced(html, start, "{", "}")
            if not obj:
                continue
            num_s = m.group(2)
            num_f = float(num_s)
            disp_num = str(int(num_f)) if num_f.is_integer() else num_s
            title = _js_str(obj, "title")
            img = _js_str(obj, "image")
            air = _js_str(obj, "airDate")
            dur_s = _js_int(obj, "duration") or 0
            desc = _clean_html_text(_js_str(obj, "description"))
            if num_f not in ep_map or (not ep_map[num_f].title and title):
                ep_map[num_f] = EpisodeInfo(
                    number=disp_num,
                    title=title,
                    image_url=img,
                    air_date=air,
                    duration_min=max(0, round(dur_s / 60)) if dur_s else 0,
                    description=desc,
                )

        # Ensure bare episode numbers without rich objects are still listed
        for n in re.findall(r"(?:[,{;]number:|\.number=)(\d+(?:\.\d+)?)", html):
            nf = float(n)
            if nf not in ep_map:
                disp = str(int(nf)) if nf.is_integer() else n
                ep_map[nf] = EpisodeInfo(number=disp)

        # Fallback: enrich missing titles/thumbnails from AniList streamingEpisodes
        if anilist_id and any(not e.title for e in ep_map.values()):
            try:
                gql = "query ($id: Int) { Media(id: $id) { streamingEpisodes { title thumbnail } } }"
                r = self.session.post(ANILIST_GQL, json={"query": gql, "variables": {"id": int(anilist_id)}}, timeout=8)
                if r.status_code == 200:
                    seps = r.json().get("data", {}).get("Media", {}).get("streamingEpisodes") or []
                    for s in seps:
                        st = s.get("title") or ""
                        mm = re.match(r"Episode\s+(\d+(?:\.\d+)?)\s*[-–:]\s*(.+)", st, re.I)
                        if mm:
                            nf = float(mm.group(1))
                            if nf in ep_map:
                                if not ep_map[nf].title:
                                    ep_map[nf].title = mm.group(2).strip()
                                if not ep_map[nf].image_url:
                                    ep_map[nf].image_url = s.get("thumbnail") or ""
            except Exception:
                pass

        return [ep_map[k] for k in sorted(ep_map.keys())]

    def fetch_franchise_relations(self, anilist_id: str) -> list[AnimeInfo]:
        """Multi-hop BFS over AniList relations to collect ALL seasons, movies, OVAs & specials of a franchise."""
        if not anilist_id or not anilist_id.isdigit():
            return []
        gql = """
        query ($id: Int) {
          Media(id: $id, type: ANIME) {
            id idMal title { english romaji } format status season seasonYear averageScore popularity episodes duration description
            coverImage { extraLarge large color } bannerImage genres
            relations {
              edges {
                relationType
                node {
                  id idMal type format status season seasonYear averageScore popularity episodes duration description
                  title { english romaji } coverImage { extraLarge large color } bannerImage genres
                }
              }
            }
          }
        }
        """

        def _to_info(m: dict) -> AnimeInfo:
            t = m.get("title") or {}
            ci = m.get("coverImage") or {}
            return AnimeInfo(
                id=f"al:{m['id']}",
                title=t.get("english") or t.get("romaji") or f"Anime {m['id']}",
                romaji=t.get("romaji") or "",
                anilist_id=str(m["id"]),
                mal_id=str(m.get("idMal") or ""),
                format=m.get("format") or "",
                status=m.get("status") or "",
                season=m.get("season") or "",
                season_year=m.get("seasonYear"),
                score=m.get("averageScore"),
                popularity=m.get("popularity") or 0,
                ep_count=m.get("episodes") or 0,
                sub_count=m.get("episodes") or 0,
                duration=m.get("duration"),
                description=_clean_html_text(m.get("description") or ""),
                cover_url=ci.get("extraLarge") or ci.get("large") or "",
                banner_url=m.get("bannerImage") or "",
                cover_color=ci.get("color") or "#F47521",
                genres=tuple(m.get("genres") or ()),
            )

        found: dict[str, AnimeInfo] = {}
        queue: list[str] = [str(anilist_id)]
        visited: set[str] = set()
        keep_rels = {"PREQUEL", "SEQUEL", "SIDE_STORY", "SUMMARY"}
        while queue and len(visited) < 6 and len(found) < 12:
            cur_id = queue.pop(0)
            if cur_id in visited:
                continue
            visited.add(cur_id)
            try:
                r = self.session.post(ANILIST_GQL, json={"query": gql, "variables": {"id": int(cur_id)}}, timeout=8)
                if r.status_code != 200:
                    continue
                root = r.json().get("data", {}).get("Media")
                if not root:
                    continue
                rid = str(root["id"])
                if rid not in found:
                    found[rid] = _to_info(root)
                for edge in (root.get("relations") or {}).get("edges") or []:
                    rel = edge.get("relationType") or ""
                    node = edge.get("node") or {}
                    if node.get("type") == "ANIME" and rel in keep_rels:
                        nid = str(node["id"])
                        if nid not in found:
                            found[nid] = _to_info(node)
                        # Only BFS along main TV/Movie sequel/prequel chain so spin-offs don't explode
                        if rel in ("PREQUEL", "SEQUEL") and node.get("format") in ("TV", "MOVIE") and nid not in visited:
                            queue.append(nid)
            except Exception:
                continue

        fmt_order = {"TV": 0, "TV_SHORT": 1, "MOVIE": 2, "OVA": 3, "ONA": 4, "SPECIAL": 5}
        return sorted(found.values(), key=lambda a: (fmt_order.get(a.format, 9), a.season_year or 9999, a.title))

    def get_weekly_schedule(self) -> list[AiringEntry]:
        """Fetch next 7 days of airing anime from AniList public GraphQL."""
        now = int(time.time())
        end = now + 7 * 86400
        gql = """
        query ($start: Int, $end: Int) {
          Page(page: 1, perPage: 50) {
            airingSchedules(airingAt_greater: $start, airingAt_lesser: $end, sort: TIME) {
              airingAt episode
              media {
                id idMal type isAdult format status season seasonYear averageScore popularity episodes duration description
                title { english romaji } coverImage { extraLarge large color } bannerImage genres
              }
            }
          }
        }
        """
        r = self.session.post(ANILIST_GQL, json={"query": gql, "variables": {"start": now, "end": end}}, timeout=12)
        r.raise_for_status()
        scheds = r.json().get("data", {}).get("Page", {}).get("airingSchedules") or []
        out: list[AiringEntry] = []
        for s in scheds:
            m = s.get("media") or {}
            if m.get("type") != "ANIME" or m.get("isAdult"):
                continue
            t = m.get("title") or {}
            ci = m.get("coverImage") or {}
            air_ts = int(s.get("airingAt") or now)
            day_idx = max(0, min(6, int((air_ts - now) // 86400)))
            out.append(AiringEntry(
                anime=AnimeInfo(
                    id=f"al:{m['id']}",
                    title=t.get("english") or t.get("romaji") or f"Anime {m['id']}",
                    romaji=t.get("romaji") or "",
                    anilist_id=str(m["id"]),
                    mal_id=str(m.get("idMal") or ""),
                    format=m.get("format") or "",
                    status=m.get("status") or "",
                    season=m.get("season") or "",
                    season_year=m.get("seasonYear"),
                    score=m.get("averageScore"),
                    popularity=m.get("popularity") or 0,
                    ep_count=m.get("episodes") or 0,
                    sub_count=m.get("episodes") or 0,
                    duration=m.get("duration"),
                    description=_clean_html_text(m.get("description") or ""),
                    cover_url=ci.get("extraLarge") or ci.get("large") or "",
                    banner_url=m.get("bannerImage") or "",
                    cover_color=ci.get("color") or "#F47521",
                    genres=tuple(m.get("genres") or ()),
                ),
                episode=int(s.get("episode") or 1),
                airing_at=air_ts,
                day_index=day_idx,
            ))
        return out

    def _parse_m3u8(self, content: str, base_url: str) -> tuple[list[tuple[str, str]], str]:
        if "#EXTM3U" not in content:
            return [], ""
        lines = [ln.strip() for ln in content.replace("\r", "").split("\n")]
        audio_url = ""
        for ln in lines:
            if ln.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in ln:
                m = re.search(r'URI="([^"]+)"', ln)
                if m and (not audio_url or "DEFAULT=YES" in ln):
                    audio_url = urljoin(base_url, m.group(1))
                    if "DEFAULT=YES" in ln:
                        break
        variants: list[tuple[str, str]] = []
        for idx, ln in enumerate(lines):
            if ln.startswith("#EXT-X-STREAM-INF:") and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if nxt and not nxt.startswith("#"):
                    m = re.search(r"RESOLUTION=\d+x(\d+)", ln)
                    q = f"{m.group(1)}p" if m else "default"
                    variants.append((q, urljoin(base_url, nxt)))
        if not variants:
            variants.append(("default", base_url))
        variants.sort(key=lambda x: int(re.search(r"\d+", x[0]).group(0)) if re.search(r"\d+", x[0]) else 0, reverse=True)
        return variants, audio_url

    def get_streams(self, anime_id: str, episode: str, mode: str = "sub") -> list[StreamOption]:
        html = self._get(f"{self.base_url}/watch/{quote(anime_id)}/x", params={"ep": str(episode)})
        tracks_idx = html.find("tracks:[")
        if tracks_idx == -1:
            raise RuntimeError(f"No streams found for episode {episode}.")
        hoisted = html[:tracks_idx]
        tracks_arr = _js_array_after(html, "tracks:[", tracks_idx)
        track_objs = _split_top_level_objects(tracks_arr)

        wanted = ["dub"] if mode == "dub" else ["ssub", "sub"]
        options: list[StreamOption] = []

        for kind in wanted:
            matched_track = next((t for t in track_objs if _js_str(t, "track") == kind), None)
            if not matched_track:
                continue
            prov_arr = _js_array_after(matched_track, "providers:[")
            jobs: list[tuple[str, str, str, str, str, str, bool]] = []
            for prov in _split_top_level_objects(prov_arr):
                prov_name = _js_str(prov, "provider") or "provider"
                sub_url = self._extract_english_sub(prov, hoisted)
                srv_arr = _js_array_after(prov, "servers:[")
                for srv in _split_top_level_objects(srv_arr):
                    srv_name = _js_str(srv, "server")
                    if not srv_name:
                        continue
                    hdr_obj = _js_obj_after(srv, "headers:{")
                    referer = _js_str(hdr_obj, "Referer") or _js_str(srv, "Referer")
                    origin = _js_str(hdr_obj, "Origin") or _js_str(srv, "Origin")
                    if not origin and referer:
                        m = re.match(r"(https?://[^/]+)", referer)
                        if m:
                            origin = m.group(1)
                    streams_arr = _js_array_after(srv, "streams:[")
                    for st in _split_top_level_objects(streams_arr):
                        st_url = _js_str(st, "url")
                        st_fmt = _js_str(st, "format")
                        if not st_url:
                            continue
                        is_hls = "hls" in st_fmt.lower() or ".m3u8" in st_url.lower()
                        if is_hls:
                            jobs.append((prov_name, srv_name, st_url, referer, origin, sub_url, True))
                        else:
                            q = _js_str(st, "quality") or "default"
                            options.append(StreamOption(
                                quality=q, provider=prov_name, server=srv_name,
                                url=st_url, referer=referer, origin=origin,
                                hls=False, sub_url=sub_url,
                            ))

            def _probe_m3u8(job):
                pn, sn, u, ref, org, sub, _ = job
                hdrs = {"User-Agent": USER_AGENT}
                if org:
                    hdrs["Origin"] = org
                if ref:
                    hdrs["Referer"] = ref
                try:
                    r_pl = requests.get(u, headers=hdrs, timeout=4.0, proxies=self.session.proxies or None, verify=self.session.verify)
                    if r_pl.status_code != 200:
                        return []
                    variants, audio_url = self._parse_m3u8(r_pl.text, u)
                    return [
                        StreamOption(
                            quality=q, provider=pn, server=sn, url=vurl,
                            referer=ref, origin=org, hls=True, audio_url=audio_url, sub_url=sub,
                        )
                        for q, vurl in variants
                    ]
                except Exception:
                    return []

            if jobs:
                with ThreadPoolExecutor(max_workers=min(10, len(jobs))) as pool:
                    for res in pool.map(_probe_m3u8, jobs):
                        options.extend(res)
            if options:
                break

        if not options:
            raise RuntimeError(f"No playable {mode.upper()} sources found for episode {episode}.")
        options.sort(key=lambda o: (o.sort_key, 1 if o.sub_url else 0), reverse=True)
        return options

    def _extract_english_sub(self, prov: str, hoisted: str) -> str:
        sub_arr = _js_array_after(prov, "subtitles:[")
        candidates = _split_top_level_objects(sub_arr)
        if not candidates:
            m = re.search(r"subtitles:([a-zA-Z_]\w*)", prov)
            if m:
                var = m.group(1)
                for mm in re.finditer(rf"{re.escape(var)}\[\d+\]=\{{[^;]*", hoisted):
                    candidates.append(mm.group(0))
        best = ""
        for c in candidates:
            lang = (_js_str(c, "language") + " " + _js_str(c, "label")).lower()
            if re.search(r"\ben\b|english", lang):
                f = _js_str(c, "file") or _js_str(c, "url")
                if f:
                    best = f
                    if "default:true" in c:
                        return best
        return best

    @staticmethod
    def available_providers(options: list[StreamOption]) -> list[str]:
        seen: list[str] = []
        for o in options:
            key = f"{o.provider} / {o.server}"
            if key not in seen:
                seen.append(key)
        return seen

    def _ordered_candidates(self, options: list[StreamOption], quality: str = "best", provider: str = "auto") -> list[StreamOption]:
        """Return streams ordered with preferred provider & quality first, then every fallback provider/server."""
        if not options:
            return []
        first_group: list[StreamOption] = []
        rest: list[StreamOption] = []
        if provider and provider.lower() != "auto":
            for o in options:
                label = f"{o.provider} / {o.server}".lower()
                if label == provider.lower() or o.provider.lower() == provider.lower():
                    first_group.append(o)
                else:
                    rest.append(o)
        else:
            first_group = list(options)

        def _sort_q(group: list[StreamOption]) -> list[StreamOption]:
            if quality == "worst":
                return sorted(group, key=lambda o: o.sort_key if o.sort_key > 0 else 99999)
            if quality == "best":
                return sorted(group, key=lambda o: (o.sort_key, 1 if o.sub_url else 0), reverse=True)
            exact = [o for o in group if quality.lower() in o.quality.lower()]
            others = [o for o in group if quality.lower() not in o.quality.lower()]
            return exact + sorted(others, key=lambda o: o.sort_key, reverse=True)

        # Deduplicate while preserving fallback order across distinct servers
        ordered = _sort_q(first_group) + _sort_q(rest)
        seen: set[tuple[str, str, str]] = set()
        out: list[StreamOption] = []
        for o in ordered:
            k = (o.provider, o.server, o.url)
            if k not in seen:
                seen.add(k)
                out.append(o)
        return out

    def probe_stream_ok(self, stream: StreamOption, timeout: int = 4) -> tuple[bool, str]:
        """Fast single-attempt reachability/Fortinet block check before launching player."""
        hdrs = {"User-Agent": USER_AGENT}
        if stream.referer:
            hdrs["Referer"] = stream.referer
        if stream.origin:
            hdrs["Origin"] = stream.origin
        try:
            r = requests.get(
                stream.url,
                headers=hdrs,
                stream=True,
                timeout=timeout,
                proxies=self.session.proxies or None,
                verify=self.session.verify,
            )
            if r.status_code >= 400:
                return False, f"HTTP {r.status_code}"
            chunk = b""
            for part in r.iter_content(chunk_size=1024):
                chunk = part
                break
            r.close()
            if chunk:
                txt = chunk.decode("utf-8", "ignore")
                blk = _detect_block(txt)
                if blk:
                    return False, blk
                if "<html" in txt[:400].lower():
                    return False, "Server returned HTML instead of video stream"
            return True, "OK"
        except Exception as e:
            return False, str(e)

    def pick_working_stream(
        self,
        options: list[StreamOption],
        quality: str = "best",
        provider: str = "auto",
    ) -> tuple[StreamOption, list[str]]:
        """Auto-failover across providers/servers if one is blocked by Fortinet or dead."""
        candidates = self._ordered_candidates(options, quality, provider)
        if not candidates:
            raise RuntimeError("No stream options available.")
        tried_servers: set[tuple[str, str]] = set()
        failed_notes: list[str] = []
        for cand in candidates:
            sk = (cand.provider, cand.server)
            if sk in tried_servers:
                continue
            tried_servers.add(sk)
            ok, reason = self.probe_stream_ok(cand)
            if ok:
                return cand, failed_notes
            failed_notes.append(f"{cand.provider}/{cand.server}: {reason}")
        # If all probes failed, still raise a detailed error
        raise RuntimeError("All providers failed or were blocked (" + "; ".join(failed_notes[:4]) + ")")

    @staticmethod
    def pick_stream(options: list[StreamOption], quality: str = "best", provider: str = "auto") -> StreamOption:
        if not options:
            raise RuntimeError("No stream options available.")
        pool = options
        if provider and provider.lower() != "auto":
            exact = [o for o in options if f"{o.provider} / {o.server}".lower() == provider.lower()]
            if exact:
                pool = exact
            else:
                by_prov = [o for o in options if o.provider.lower() == provider.lower()]
                if by_prov:
                    pool = by_prov
        if quality == "best":
            return pool[0]
        if quality == "worst":
            numbered = [o for o in pool if o.sort_key > 0]
            return numbered[-1] if numbered else pool[-1]
        for o in pool:
            if quality.lower() in o.quality.lower():
                return o
        return pool[0]

    def get_next_episode_info(self, title: str) -> str:
        """Fetch next airing countdown from animeschedule.net (same source as ani-cli -N)."""
        try:
            r = self.session.get(f"{ANIMESCHEDULE_BASE}/api/v3/anime", params={"q": title}, timeout=8)
            r.raise_for_status()
            data = r.json()
            entries = data.get("anime") or data if isinstance(data, dict) else data
            if not entries:
                return "No airing schedule found."
            first = entries[0]
            status = first.get("status", "Unknown")
            if status == "Finished":
                return "Series finished airing."
            route = first.get("route")
            if not route:
                return f"Status: {status}"
            pg = self.session.get(f"{ANIMESCHEDULE_BASE}/anime/{route}", timeout=8).text
            ep = re.search(r'release-time-type-subs"[^>]*><span class="release-time-episode-number">Episode (\d+)</span>', pg)
            dt = re.search(r'class="countdown-time" datetime="([^"]+)"', pg)
            if ep and dt:
                return f"Next Sub: Ep {ep.group(1)} · {dt.group(1)[:16].replace('T', ' ')} UTC"
            return f"Status: {status}"
        except Exception:
            return "Schedule unavailable."


# ---------------------------------------------------------------------------
# Robust image fetcher (SHA-256 disk cache + Referer + PIL-safe decode)
# ---------------------------------------------------------------------------

_IMG_LOCK = threading.Lock()
_IMG_SESSION: Optional[requests.Session] = None


def _get_img_session(proxy: str = "", verify_ssl: bool = True) -> requests.Session:
    global _IMG_SESSION
    with _IMG_LOCK:
        if _IMG_SESSION is None:
            _IMG_SESSION = _build_session(proxy=proxy, verify_ssl=verify_ssl)
        return _IMG_SESSION


def reset_image_session(proxy: str = "", verify_ssl: bool = True) -> None:
    global _IMG_SESSION
    with _IMG_LOCK:
        _IMG_SESSION = _build_session(proxy=proxy, verify_ssl=verify_ssl)


def fetch_image_bytes(url: str, proxy: str = "", verify_ssl: bool = True) -> Optional[bytes]:
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    ext = Path(urlparse(url).path).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".img"
    cache_path = CACHE_DIR / f"{digest}{ext}"
    if cache_path.exists() and cache_path.stat().st_size > 200:
        try:
            return cache_path.read_bytes()
        except Exception:
            pass
    sess = _get_img_session(proxy, verify_ssl)
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://anilist.co/",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    for attempt in range(2):
        try:
            r = sess.get(url, headers=headers, timeout=12)
            if r.status_code == 200 and r.content and len(r.content) > 200:
                ct = r.headers.get("Content-Type", "").lower()
                if "text/html" in ct:
                    return None
                cache_path.write_bytes(r.content)
                return r.content
        except Exception:
            time.sleep(0.3 * (attempt + 1))
    return None


# ---------------------------------------------------------------------------
# Playback (mpv / VLC / custom)
# ---------------------------------------------------------------------------

def launch_player(stream: StreamOption, title: str, player_path: Optional[str] = None, extra_flags: str = "") -> subprocess.Popen:
    exe = player_path or find_mpv() or find_vlc()
    if not exe or not Path(exe).exists():
        raise RuntimeError("No video player found. Set mpv.exe or vlc.exe path in Settings.")
    is_vlc = "vlc" in Path(exe).name.lower()
    if is_vlc:
        cmd = [exe, "--play-and-exit", f"--meta-title={title}"]
        if stream.referer:
            cmd.append(f"--http-referrer={stream.referer}")
        if extra_flags.strip():
            cmd.extend(extra_flags.strip().split())
        cmd.append(stream.url)
        if stream.sub_url:
            cmd.append(f":input-slave={stream.sub_url}")
    else:
        cmd = [exe, f"--force-media-title={title}"]
        if stream.referer:
            cmd.append(f"--referrer={stream.referer}")
        if stream.origin:
            cmd.append(f"--http-header-fields=Origin: {stream.origin}")
        if stream.hls and not stream.sub_url:
            cmd.append("--demuxer-lavf-format=hls")
        if stream.audio_url:
            cmd.append(f"--audio-file={stream.audio_url}")
        if stream.sub_url:
            cmd.append(f"--sub-file={stream.sub_url}")
        if extra_flags.strip():
            cmd.extend(extra_flags.strip().split())
        cmd.append(stream.url)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)


def launch_local_file(path: str, player_path: Optional[str] = None) -> None:
    exe = player_path or find_mpv() or find_vlc()
    if exe and Path(exe).exists():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([exe, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    else:
        os.startfile(path)


# ---------------------------------------------------------------------------
# Pure-Python HLS / MP4 Downloader (Pause + Cancel + AES-128 + optional ffmpeg)
# ---------------------------------------------------------------------------

def _decrypt_aes128(data: bytes, key: bytes, iv: bytes) -> bytes:
    from Crypto.Cipher import AES
    return AES.new(key, AES.MODE_CBC, iv).decrypt(data)


def download_stream(
    stream: StreamOption,
    out_dir: Path,
    base_name: str,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    pause_event: Optional[threading.Event] = None,
    proxy: str = "",
    verify_ssl: bool = True,
    max_workers: int = 20,
) -> tuple[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename(base_name)
    sess = _build_session(proxy=proxy, verify_ssl=verify_ssl)
    headers = {"User-Agent": USER_AGENT}
    if stream.referer:
        headers["Referer"] = stream.referer
    if stream.origin:
        headers["Origin"] = stream.origin
    sess.headers.update(headers)

    def _wait_pause() -> None:
        while pause_event and pause_event.is_set():
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Download cancelled.")
            time.sleep(0.2)

    # Subtitle download
    sub_path = ""
    if stream.sub_url:
        try:
            sr = sess.get(stream.sub_url, timeout=15)
            if sr.status_code == 200 and sr.content:
                sp = out_dir / f"{safe}.vtt"
                sp.write_bytes(sr.content)
                sub_path = str(sp)
        except Exception:
            pass

    if not stream.hls and ".m3u8" not in stream.url.lower():
        out_path = out_dir / f"{safe}.mp4"
        with sess.get(stream.url, stream=True, timeout=30) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length", 0))
            done = 0
            t0 = time.time()
            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    _wait_pause()
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Download cancelled.")
                    if chunk:
                        f.write(chunk)
                        done += len(chunk)
                        if progress_cb and total > 0:
                            dt = max(time.time() - t0, 0.1)
                            speed = done / dt / (1024 * 1024)
                            progress_cb(done / total, f"{speed:.1f} MB/s")
        return str(out_path), sub_path

    pl_text = sess.get(stream.url, timeout=15).text
    lines = [ln.strip() for ln in pl_text.replace("\r", "").split("\n") if ln.strip()]
    if any(ln.startswith("#EXT-X-STREAM-INF:") for ln in lines):
        for i, ln in enumerate(lines):
            if ln.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines):
                variant_url = urljoin(stream.url, lines[i + 1])
                pl_text = sess.get(variant_url, timeout=15).text
                lines = [l.strip() for l in pl_text.replace("\r", "").split("\n") if l.strip()]
                stream_base = variant_url
                break
        else:
            stream_base = stream.url
    else:
        stream_base = stream.url

    segments: list[tuple[int, str, Optional[bytes], int]] = []
    current_key: Optional[bytes] = None
    seq = 0
    key_cache: dict[str, bytes] = {}
    mseq = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", pl_text)
    if mseq:
        seq = int(mseq.group(1))
    for ln in lines:
        if ln.startswith("#EXT-X-KEY:"):
            if "METHOD=AES-128" in ln:
                um = re.search(r'URI="([^"]+)"', ln)
                if um:
                    kurl = urljoin(stream_base, um.group(1))
                    if kurl not in key_cache:
                        key_cache[kurl] = sess.get(kurl, timeout=15).content
                    current_key = key_cache[kurl]
            elif "METHOD=NONE" in ln:
                current_key = None
        elif not ln.startswith("#"):
            segments.append((len(segments), urljoin(stream_base, ln), current_key, seq))
            seq += 1

    if not segments:
        raise RuntimeError("HLS playlist contained no downloadable segments.")

    results: dict[int, bytes] = {}
    total_segs = len(segments)
    bytes_done = 0
    done_segs = 0
    t0 = time.time()
    lock = threading.Lock()

    def _fetch(item: tuple[int, str, Optional[bytes], int]) -> tuple[int, bytes]:
        idx, url, key, s_num = item
        last_err = None
        for attempt in range(4):
            _wait_pause()
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Download cancelled.")
            try:
                rr = sess.get(url, timeout=20)
                rr.raise_for_status()
                raw = rr.content
                if len(raw) < 2000 and b"<html" in raw[:500].lower():
                    blk = _detect_block(raw.decode("utf-8", "ignore"))
                    raise FirewallBlockError(blk or "Segment returned HTML / block page")
                if key:
                    raw = _decrypt_aes128(raw, key, s_num.to_bytes(16, "big"))
                return idx, raw
            except FirewallBlockError:
                raise
            except Exception as exc:
                last_err = exc
                time.sleep(0.35 * (attempt + 1) + random.uniform(0, 0.25))
        raise RuntimeError(f"Segment {idx} failed: {last_err}")

    with ThreadPoolExecutor(max_workers=max(4, min(32, int(max_workers)))) as pool:
        futs = [pool.submit(_fetch, seg) for seg in segments]
        for fut in as_completed(futs):
            if cancel_event and cancel_event.is_set():
                pool.shutdown(wait=False, cancel_futures=True)
                raise RuntimeError("Download cancelled.")
            idx, data = fut.result()
            results[idx] = data
            with lock:
                done_segs += 1
                bytes_done += len(data)
                if progress_cb:
                    dt = max(time.time() - t0, 0.1)
                    speed = bytes_done / dt / (1024 * 1024)
                    progress_cb(done_segs / total_segs, f"{done_segs}/{total_segs} segs · {speed:.1f} MB/s")

    ts_path = out_dir / f"{safe}.ts"
    part_path = out_dir / f"{safe}.ts.part"
    with open(part_path, "wb", buffering=1024 * 1024) as f:
        for idx in range(total_segs):
            f.write(results[idx])
    if part_path.stat().st_size < 50_000:
        part_path.unlink(missing_ok=True)
        raise RuntimeError("Downloaded stream was unexpectedly small / possibly blocked.")
    part_path.replace(ts_path)

    ffmpeg = find_ffmpeg()
    if ffmpeg:
        mp4_path = out_dir / f"{safe}.mp4"
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(ts_path)]
        if sub_path:
            cmd += ["-i", sub_path, "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text"]
        else:
            cmd += ["-c", "copy"]
        cmd.append(str(mp4_path))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(cmd, creationflags=flags)
        if res.returncode == 0 and mp4_path.exists():
            ts_path.unlink(missing_ok=True)
            return str(mp4_path), sub_path

    return str(ts_path), sub_path
