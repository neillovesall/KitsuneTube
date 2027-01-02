"""Manga Hub for KitsuneTube — WeebCentral primary (complete chapters!) + MangaDex fallback + lag-free reader."""
from __future__ import annotations

import hashlib
import io
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from api import CACHE_DIR, LibraryStore, sanitize_filename
from icons import svg_icon, svg_pixmap

WEEBCENTRAL_BASE = "https://weebcentral.com"
MANGADEX_API = "https://api.mangadex.org"
MANGADEX_COVERS = "https://uploads.mangadex.org/covers"
DEFAULT_MANGA_DIR = Path.home() / "Videos" / "KitsuneTube" / "Manga"

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

ORANGE = "#F47521"
ORANGE_LIGHT = "#FFA14E"
SAKURA = "#FF99B8"
CRIMSON = "#FF4F79"
TEXT = "#F8F6FC"
MUTED = "#A7A2BA"
BORDER = "rgba(255, 194, 212, 34)"
GLASS_PANEL = "rgba(17, 14, 28, 232)"
GLASS_CARD = "rgba(21, 17, 34, 236)"
GLASS_CARD_HOVER = "rgba(33, 27, 52, 245)"
READER_BG = "#0B0A12"
GREEN = "#39D282"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class MangaInfo:
    id: str
    title: str
    source: str = "weebcentral"  # "weebcentral" | "mangadex"
    description: str = ""
    status: str = ""
    year: Optional[int] = None
    cover_url: str = ""
    tags: tuple[str, ...] = ()


@dataclass
class ChapterInfo:
    id: str
    chapter: str
    source: str = "weebcentral"
    title: str = ""
    pages: int = 0
    publish_date: str = ""


# ---------------------------------------------------------------------------
# Image Fetcher (per-source headers + disk cache + HTML anti-hotlink rejection)
# ---------------------------------------------------------------------------

def _fetch_manga_img(url: str, source: str = "weebcentral") -> Optional[bytes]:
    if not url:
        return None
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    ext = Path(url.split("?")[0]).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    cp = CACHE_DIR / f"mg_{digest}{ext}"
    if cp.exists() and cp.stat().st_size > 200:
        try:
            raw = cp.read_bytes()
            if not raw[:40].lstrip().lower().startswith((b"<!doctype", b"<html")):
                return raw
            cp.unlink(missing_ok=True)
        except Exception:
            pass
    hdrs = (
        {"User-Agent": BROWSER_UA, "Referer": "https://weebcentral.com/"}
        if source == "weebcentral" or "planeptune" in url or "compsci88" in url
        else {"User-Agent": "KitsuneTube/1.1"}
    )
    for attempt in range(2):
        try:
            r = requests.get(url, headers=hdrs, timeout=14)
            ct = (r.headers.get("Content-Type") or "").lower()
            if r.status_code == 200 and r.content and len(r.content) > 200 and ("image" in ct or r.content[:2] == b"\xff\xd8" or r.content[:4] == b"\x89PNG"):
                cp.write_bytes(r.content)
                return r.content
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# Unified Multi-Source Manga Client (WeebCentral primary + MangaDex fallback)
# ---------------------------------------------------------------------------

class MangaClient:
    def __init__(self, settings: Optional[dict] = None) -> None:
        self.settings = settings or {}
        self.wc_sess = requests.Session()
        self.wc_sess.headers.update({"User-Agent": BROWSER_UA})
        self.mdx_sess = requests.Session()
        self.mdx_sess.headers.update({"User-Agent": "KitsuneTube/1.1"})

    def _opts(self) -> dict:
        proxy = (self.settings.get("proxy_url") or "").strip()
        return {
            "proxies": {"http": proxy, "https": proxy} if proxy else None,
            "verify": bool(self.settings.get("verify_ssl", True)),
        }

    # ---- WeebCentral (complete official chapters for Shonen Jump, etc.!) ----
    def _wc_search(self, query: str, limit: int = 24) -> list[MangaInfo]:
        r = self.wc_sess.get(
            f"{WEEBCENTRAL_BASE}/search/data",
            params={"text": query.strip(), "limit": limit, "official": "Any", "display_mode": "Full Display"},
            timeout=12,
            **self._opts(),
        )
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        seen: set[str] = set()
        out: list[MangaInfo] = []
        for article in soup.find_all("article"):
            a = article.find("a", href=re.compile(r"/series/[A-Z0-9]+/"))
            if not a:
                continue
            m = re.search(r"/series/([A-Z0-9]+)/([^/]+)", a["href"])
            if not m or m.group(1) in seen:
                continue
            sid, slug = m.group(1), m.group(2)
            seen.add(sid)
            # Clean title
            title = slug.replace("-", " ").strip()
            for el in article.find_all(class_=re.compile(r"text-ellipsis|line-clamp")):
                cand = el.get_text(" ", strip=True)
                if cand and cand.lower() not in ("official", "hot", "new", "complete", "ongoing") and len(cand) < 120:
                    title = cand
                    break
            img = article.find("img", src=True)
            cov = img["src"] if img else ""
            if cov.startswith("/"):
                cov = urljoin(WEEBCENTRAL_BASE, cov)
            year_m = re.search(r"\b(19\d\d|20\d\d)\b", article.get_text(" ", strip=True))
            status = ""
            low = article.get_text(" ", strip=True).lower()
            for st in ("ongoing", "complete", "hiatus", "canceled"):
                if st in low:
                    status = st.capitalize()
                    break
            out.append(MangaInfo(
                id=sid,
                title=title,
                source="weebcentral",
                status=status,
                year=int(year_m.group(1)) if year_m else None,
                cover_url=cov,
            ))
        return out

    def _wc_trending(self, limit: int = 24) -> list[MangaInfo]:
        r = self.wc_sess.get(
            f"{WEEBCENTRAL_BASE}/search/data",
            params={"sort": "Popularity", "order": "Descending", "limit": limit, "official": "Any", "display_mode": "Full Display"},
            timeout=12,
            **self._opts(),
        )
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        seen: set[str] = set()
        out: list[MangaInfo] = []
        for article in soup.find_all("article"):
            a = article.find("a", href=re.compile(r"/series/[A-Z0-9]+/"))
            if not a:
                continue
            m = re.search(r"/series/([A-Z0-9]+)/([^/]+)", a["href"])
            if not m or m.group(1) in seen:
                continue
            sid, slug = m.group(1), m.group(2)
            seen.add(sid)
            title = slug.replace("-", " ").strip()
            for el in article.find_all(class_=re.compile(r"text-ellipsis|line-clamp")):
                cand = el.get_text(" ", strip=True)
                if cand and cand.lower() not in ("official", "hot", "new", "complete", "ongoing") and len(cand) < 120:
                    title = cand
                    break
            img = article.find("img", src=True)
            cov = img["src"] if img else ""
            if cov.startswith("/"):
                cov = urljoin(WEEBCENTRAL_BASE, cov)
            year_m = re.search(r"\b(19\d\d|20\d\d)\b", article.get_text(" ", strip=True))
            status = ""
            low = article.get_text(" ", strip=True).lower()
            for st in ("ongoing", "complete", "hiatus", "canceled"):
                if st in low:
                    status = st.capitalize()
                    break
            out.append(MangaInfo(
                id=sid,
                title=title,
                source="weebcentral",
                status=status,
                year=int(year_m.group(1)) if year_m else None,
                cover_url=cov,
            ))
        return out

    def _wc_chapters(self, series_id: str) -> list[ChapterInfo]:
        r = self.wc_sess.get(f"{WEEBCENTRAL_BASE}/series/{series_id}/full-chapter-list", timeout=14, **self._opts())
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        out: list[ChapterInfo] = []
        seen: set[str] = set()
        for a in soup.find_all("a", href=re.compile(r"/chapters/[A-Z0-9]+")):
            href = a["href"]
            cid_m = re.search(r"/chapters/([A-Z0-9]+)", href)
            if not cid_m or cid_m.group(1) in seen:
                continue
            cid = cid_m.group(1)
            seen.add(cid)
            raw_txt = a.get_text(" ", strip=True)
            # Clean "Last Read ..." and ISO timestamps from label
            cleaned = re.sub(r"Last Read.*$", "", raw_txt, flags=re.I).strip()
            num_m = re.search(r"(\d+(?:\.\d+)?)", cleaned)
            ch_num = num_m.group(1) if num_m else str(len(out) + 1)
            date_m = re.search(r"(\d{4}-\d{2}-\d{2})", raw_txt)
            # Extract optional title beyond "Chapter N"
            title = re.sub(r"^(Chapter|Episode|Ch\.?)\s*\d+(?:\.\d+)?\s*[-:]*\s*", "", cleaned, flags=re.I).strip()
            if title == cleaned:
                title = ""
            out.append(ChapterInfo(
                id=cid,
                chapter=ch_num,
                source="weebcentral",
                title=title[:80],
                publish_date=date_m.group(1) if date_m else "",
            ))
        # Reverse to ascending (Ch 1 -> latest)
        def _sk(ci: ChapterInfo) -> float:
            try:
                return float(ci.chapter)
            except Exception:
                return 99999.0
        return sorted(out, key=_sk)

    def _wc_pages(self, chapter_id: str) -> list[str]:
        r = self.wc_sess.get(
            f"{WEEBCENTRAL_BASE}/chapters/{chapter_id}/images",
            params={"is_prev": "False", "current_page": "1", "reading_style": "long_strip"},
            timeout=14,
            **self._opts(),
        )
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        imgs: list[str] = []
        for im in soup.find_all("img", src=True):
            src = im["src"]
            if any(skip in src.lower() for skip in ("logo", "brand", "avatar", "icon")):
                continue
            imgs.append(urljoin(WEEBCENTRAL_BASE, src) if src.startswith("/") else src)
        return imgs

    def _wc_synopsis(self, series_id: str) -> str:
        try:
            r = self.wc_sess.get(f"{WEEBCENTRAL_BASE}/series/{series_id}", timeout=10, **self._opts())
            if r.status_code != 200:
                return ""
            soup = BeautifulSoup(r.text, "html.parser")
            p = soup.find("p", class_=re.compile(r"whitespace-pre-line"))
            if p and p.get_text(strip=True):
                return p.get_text(" ", strip=True)
            meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
            txt = (meta.get("content") or "").strip() if meta else ""
            if "online for free at weeb central" in txt.lower():
                return ""
            return txt
        except Exception:
            return ""

    # ---- MangaDex fallback ----
    def _mdx_parse(self, m: dict) -> MangaInfo:
        attrs = m.get("attributes") or {}
        titles = attrs.get("title") or {}
        title = titles.get("en") or titles.get("ja-ro") or next(iter(titles.values()), "Untitled")
        descs = attrs.get("description") or {}
        desc = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", descs.get("en") or next(iter(descs.values()), "")).strip()
        cov_file = next(
            (rel["attributes"].get("fileName") for rel in (m.get("relationships") or []) if rel.get("type") == "cover_art" and isinstance(rel.get("attributes"), dict)),
            "",
        )
        return MangaInfo(
            id=m["id"],
            title=title,
            source="mangadex",
            description=desc,
            status=(attrs.get("status") or "").capitalize(),
            year=attrs.get("year"),
            cover_url=f"{MANGADEX_COVERS}/{m['id']}/{cov_file}.256.jpg" if cov_file else "",
        )

    def _mdx_search(self, query: str, limit: int = 24) -> list[MangaInfo]:
        r = self.mdx_sess.get(
            f"{MANGADEX_API}/manga",
            params={"title": query.strip(), "limit": limit, "includes[]": ["cover_art"], "contentRating[]": ["safe", "suggestive"], "order[relevance]": "desc"},
            timeout=12, **self._opts(),
        )
        r.raise_for_status()
        return [self._mdx_parse(m) for m in (r.json().get("data") or [])]

    def _mdx_trending(self, limit: int = 24) -> list[MangaInfo]:
        r = self.mdx_sess.get(
            f"{MANGADEX_API}/manga",
            params={"limit": limit, "includes[]": ["cover_art"], "contentRating[]": ["safe", "suggestive"], "order[followedCount]": "desc", "availableTranslatedLanguage[]": ["en"]},
            timeout=12, **self._opts(),
        )
        r.raise_for_status()
        return [self._mdx_parse(m) for m in (r.json().get("data") or [])]

    def _mdx_chapters(self, manga_id: str) -> list[ChapterInfo]:
        seen: dict[str, ChapterInfo] = {}
        offset = 0
        while offset < 400:
            r = self.mdx_sess.get(
                f"{MANGADEX_API}/manga/{manga_id}/feed",
                params={"translatedLanguage[]": ["en"], "order[chapter]": "asc", "limit": 100, "offset": offset},
                timeout=12, **self._opts(),
            )
            r.raise_for_status()
            batch = r.json().get("data") or []
            if not batch:
                break
            for c in batch:
                attrs = c.get("attributes") or {}
                pages = int(attrs.get("pages") or 0)
                if pages <= 0 or attrs.get("externalUrl"):
                    continue
                ch_num = str(attrs.get("chapter") or "0")
                info = ChapterInfo(
                    id=c["id"], chapter=ch_num, source="mangadex",
                    title=attrs.get("title") or "", pages=pages,
                    publish_date=(attrs.get("publishAt") or "")[:10],
                )
                if ch_num not in seen or pages > seen[ch_num].pages:
                    seen[ch_num] = info
            if len(batch) < 100:
                break
            offset += 100
        return sorted(seen.values(), key=lambda ci: float(ci.chapter) if re.match(r"^\d+(\.\d+)?$", ci.chapter) else 99999.0)

    def _mdx_pages(self, chapter_id: str) -> list[str]:
        r = self.mdx_sess.get(f"{MANGADEX_API}/at-home/server/{chapter_id}", timeout=12, **self._opts())
        r.raise_for_status()
        d = r.json()
        base = d.get("baseUrl") or ""
        ch = d.get("chapter") or {}
        # Use dataSaver for 4x faster loading & zero lag!
        files = ch.get("dataSaver") or ch.get("data") or []
        folder = "data-saver" if ch.get("dataSaver") else "data"
        return [f"{base}/{folder}/{ch.get('hash', '')}/{fn}" for fn in files]

    # ---- Public Unified API ----
    def search(self, query: str, source: str = "weebcentral") -> list[MangaInfo]:
        if source == "mangadex":
            return self._mdx_search(query)
        try:
            res = self._wc_search(query)
            if res:
                return res
        except Exception:
            pass
        return self._mdx_search(query)

    def trending(self, source: str = "weebcentral") -> list[MangaInfo]:
        if source == "mangadex":
            return self._mdx_trending()
        try:
            res = self._wc_trending()
            if res:
                return res
        except Exception:
            pass
        return self._mdx_trending()

    def get_chapters(self, manga: MangaInfo) -> list[ChapterInfo]:
        return self._wc_chapters(manga.id) if manga.source == "weebcentral" else self._mdx_chapters(manga.id)

    def get_description(self, manga: MangaInfo) -> str:
        if manga.description:
            return manga.description
        return self._wc_synopsis(manga.id) if manga.source == "weebcentral" else ""

    def get_pages(self, chapter: ChapterInfo) -> list[str]:
        return self._wc_pages(chapter.id) if chapter.source == "weebcentral" else self._mdx_pages(chapter.id)

    def download_chapter_cbz(self, manga_title: str, chapter: ChapterInfo) -> str:
        pages = self.get_pages(chapter)
        if not pages:
            raise RuntimeError("No pages returned.")
        folder = DEFAULT_MANGA_DIR / sanitize_filename(manga_title)
        folder.mkdir(parents=True, exist_ok=True)
        cbz_path = folder / (sanitize_filename(f"{manga_title} - Ch {chapter.chapter}") + ".cbz")
        results: dict[int, tuple[str, bytes]] = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(_fetch_manga_img, u, chapter.source): i for i, u in enumerate(pages)}
            for fut in as_completed(futs):
                i = futs[fut]
                raw = fut.result()
                if raw:
                    ext = Path(pages[i].split("?")[0]).suffix or ".jpg"
                    results[i] = (f"{i + 1:03d}{ext}", raw)
        with zipfile.ZipFile(cbz_path, "w", zipfile.ZIP_STORED) as zf:
            for i in sorted(results.keys()):
                zf.writestr(*results[i])
        return str(cbz_path)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _Sig(QObject):
    result = Signal(object)
    error = Signal(str)
    finished = Signal()


_WORKERS: set = set()


class _Run(QRunnable):
    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.sig = _Sig()
        _WORKERS.add(self)
        self.sig.finished.connect(lambda: _WORKERS.discard(self), Qt.QueuedConnection)

    def run(self) -> None:
        try:
            self.sig.result.emit(self.fn(*self.args, **self.kwargs))
        except Exception as exc:
            self.sig.error.emit(str(exc))
        finally:
            self.sig.finished.emit()


def _clear_layout(lay) -> None:
    while lay.count():
        ch = lay.takeAt(0)
        w = ch.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif ch.layout() is not None:
            _clear_layout(ch.layout())


def _decode_pm(raw: bytes) -> QPixmap:
    pm = QPixmap()
    if pm.loadFromData(raw) and not pm.isNull():
        return pm
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
        qi = QImage(im.tobytes("raw", "RGBA"), im.width, im.height, im.width * 4, QImage.Format_RGBA8888).copy()
        return QPixmap.fromImage(qi)
    except Exception:
        return QPixmap()


def _round_cover(raw: bytes, w: int, h: int, radius: int = 9) -> QPixmap:
    src = _decode_pm(raw)
    if src.isNull():
        return QPixmap()
    sc = src.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    cr = sc.copy(max(0, (sc.width() - w) // 2), max(0, (sc.height() - h) // 2), w, h)
    out = QPixmap(w, h)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, w, h, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cr)
    grad = QLinearGradient(0, h * 0.6, 0, h)
    grad.setColorAt(0.0, QColor(0, 0, 0, 0))
    grad.setColorAt(1.0, QColor(9, 8, 18, 220))
    p.fillRect(0, 0, w, h, grad)
    p.end()
    return out


def _elide_two_lines(text: str, font: QFont, width: int) -> str:
    fm = QFontMetrics(font)
    words = (text or "").split()
    if not words:
        return ""
    line1: list[str] = []
    idx = 0
    while idx < len(words):
        cand = " ".join(line1 + [words[idx]])
        if not line1 or fm.horizontalAdvance(cand) <= width:
            line1.append(words[idx])
            idx += 1
        else:
            break
    if idx >= len(words):
        return fm.elidedText(" ".join(line1), Qt.ElideRight, width)
    line2 = fm.elidedText(" ".join(words[idx:]), Qt.ElideRight, width)
    return " ".join(line1) + "\n" + line2


class _MangaCard(QFrame):
    clicked = Signal(object)

    def __init__(self, manga: MangaInfo, pool: QThreadPool, card_w: int = 196):
        super().__init__()
        self.manga = manga
        img_w = card_w - 12
        img_h = int(img_w * 1.38)
        self.setObjectName("mangaCard")
        self.setFixedSize(card_w, img_h + 76)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(f"QFrame#mangaCard {{ background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 8)
        lay.setSpacing(5)

        self.img = QLabel()
        self.img.setFixedSize(img_w, img_h)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet(f"background: {GLASS_PANEL}; border-radius: 9px;")
        self.img.setPixmap(svg_pixmap("book", MUTED, 28))
        lay.addWidget(self.img)

        src_lbl = "WEEBCENTRAL" if manga.source == "weebcentral" else "MANGADEX"
        badge = QLabel(src_lbl, self.img)
        badge.move(7, 7)
        badge.setStyleSheet(
            f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CRIMSON}, stop:1 {ORANGE});"
            "color: #FFFFFF; border-radius: 5px; padding: 2px 6px; font-size: 8.5px; font-weight: 800;"
        )
        badge.adjustSize()

        tfont = QFont()
        tfont.setPixelSize(12)
        tfont.setBold(True)
        tl = QLabel(_elide_two_lines(manga.title, tfont, img_w - 4))
        tl.setFont(tfont)
        tl.setFixedHeight(36)
        tl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        tl.setStyleSheet("background: transparent; color: #F8F6FC;")
        lay.addWidget(tl)

        meta = "  ·  ".join([x for x in [str(manga.year) if manga.year else "", manga.status] if x]) or "Manga"
        ml = QLabel(meta)
        ml.setStyleSheet(f"background: transparent; color: {SAKURA}; font-size: 10.5px; font-weight: 600;")
        lay.addWidget(ml)

        if manga.cover_url:
            r = _Run(_fetch_manga_img, manga.cover_url, manga.source)
            r.sig.result.connect(lambda d: self.img.setPixmap(_round_cover(d, img_w, img_h, 9)) if d else None)
            pool.start(r)

    def enterEvent(self, e) -> None:
        self.setStyleSheet(f"QFrame#mangaCard {{ background: {GLASS_CARD_HOVER}; border: 1.5px solid {SAKURA}; border-radius: 12px; }}")
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.setStyleSheet(f"QFrame#mangaCard {{ background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}")
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self.manga)
        super().mousePressEvent(e)


# ---------------------------------------------------------------------------
# Manga Hub Page (Responsive Grid + Complete Chapters + Lag-Free Reader!)
# ---------------------------------------------------------------------------

class MangaPage(QWidget):
    toast_msg = Signal(str, bool)
    reader_active = Signal(bool)  # pauses animated backdrop while reading!

    def __init__(self, store: LibraryStore, pool: QThreadPool, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.store = store
        self.pool = pool
        self.client = MangaClient(store.settings)
        self._loaded_initial = False
        self._items: list[MangaInfo] = []
        self._last_cols = 0
        self.current_manga: Optional[MangaInfo] = None
        self.current_chapters: list[ChapterInfo] = []
        self.current_ch_idx: int = 0
        self.current_pages: list[str] = []
        self.page_idx: int = 0
        self.zoom_w: int = 860
        self._reader_gen: int = 0
        self._pending_labels: list[tuple[int, str, QLabel]] = []
        self._loading_batch: bool = False

        self.stack = QStackedWidget(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.stack)

        self.browse_w = self._build_browse()
        self.detail_w = self._build_detail()
        self.reader_w = self._build_reader()
        self.stack.addWidget(self.browse_w)
        self.stack.addWidget(self.detail_w)
        self.stack.addWidget(self.reader_w)

    def ensure_loaded(self) -> None:
        if not self._loaded_initial:
            self._loaded_initial = True
            self._load_trending()

    def _set_view(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self.reader_active.emit(idx == 2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.stack.currentIndex() == 0 and self._items:
            cols = self._calc_cols()
            if cols != self._last_cols:
                self._reflow_grid()

    def _calc_cols(self) -> int:
        vw = max(600, self.m_scroll.viewport().width() - 48)
        return max(3, vw // 214)

    # ---- Browse ----
    def _build_browse(self) -> QWidget:
        self.m_scroll = QScrollArea()
        self.m_scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 20, 24, 24)
        v.setSpacing(14)

        top = QHBoxLayout()
        h = QLabel("Manga Hub")
        h.setProperty("class", "sectionTitle")
        top.addWidget(h)
        jp = QLabel("漫画")
        jp.setProperty("class", "sectionJp")
        top.addWidget(jp)
        top.addStretch(1)
        self.src_box = QComboBox()
        self.src_box.addItem("WeebCentral (Full)", "weebcentral")
        self.src_box.addItem("MangaDex", "mangadex")
        self.src_box.currentIndexChanged.connect(lambda: self._do_search() if self.m_search.text().strip() else self._load_trending())
        top.addWidget(self.src_box)
        v.addLayout(top)

        srow = QHBoxLayout()
        self.m_search = QLineEdit()
        self.m_search.setObjectName("searchInput")
        self.m_search.setClearButtonEnabled(True)
        self.m_search.setPlaceholderText("Search manga (Jujutsu Kaisen, Berserk, One Piece, Kaguya-sama)...")
        self.m_search.returnPressed.connect(self._do_search)
        srow.addWidget(self.m_search, 1)

        sbtn = QPushButton(" Search Manga")
        sbtn.setObjectName("primaryBtn")
        sbtn.setIcon(svg_icon("search", "#120B08", 14))
        sbtn.clicked.connect(self._do_search)
        srow.addWidget(sbtn)

        tbtn = QPushButton(" Popular")
        tbtn.setObjectName("secondaryBtn")
        tbtn.setIcon(svg_icon("flame", ORANGE, 14))
        tbtn.clicked.connect(lambda: (self.m_search.clear(), self._load_trending()))
        srow.addWidget(tbtn)
        v.addLayout(srow)

        self.m_status = QLabel("Loading popular manga...")
        self.m_status.setStyleSheet(f"color: {MUTED}; background: transparent;")
        v.addWidget(self.m_status)

        gh = QWidget()
        self.m_grid = QGridLayout(gh)
        self.m_grid.setSpacing(16)
        self.m_grid.setContentsMargins(0, 0, 0, 0)
        self.m_grid.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        v.addWidget(gh)
        v.addStretch(1)
        self.m_scroll.setWidget(c)
        return self.m_scroll

    def _load_trending(self) -> None:
        src = self.src_box.currentData() or "weebcentral"
        self.m_status.setText(f"Loading popular manga from {src.title()}...")
        self.m_status.show()
        r = _Run(self.client.trending, src)
        r.sig.result.connect(self._on_manga_list)
        r.sig.error.connect(lambda e: self.m_status.setText(f"Error: {e}"))
        self.pool.start(r)

    def _do_search(self) -> None:
        q = self.m_search.text().strip()
        if not q:
            self._load_trending()
            return
        src = self.src_box.currentData() or "weebcentral"
        self.m_status.setText(f'Searching "{q}" on {src.title()}...')
        self.m_status.show()
        r = _Run(self.client.search, q, src)
        r.sig.result.connect(self._on_manga_list)
        r.sig.error.connect(lambda e: self.m_status.setText(f"Search error: {e}"))
        self.pool.start(r)

    def _on_manga_list(self, items: list[MangaInfo]) -> None:
        self._items = items
        if not items:
            _clear_layout(self.m_grid)
            self.m_status.setText("No manga found.")
            self.m_status.show()
            return
        self.m_status.hide()
        self._reflow_grid()

    def _reflow_grid(self) -> None:
        _clear_layout(self.m_grid)
        cols = self._calc_cols()
        self._last_cols = cols
        vw = max(600, self.m_scroll.viewport().width() - 48)
        card_w = max(172, min(218, (vw - (cols - 1) * 16) // cols))
        for i, m in enumerate(self._items):
            card = _MangaCard(m, self.pool, card_w=card_w)
            card.clicked.connect(self.open_detail)
            self.m_grid.addWidget(card, i // cols, i % cols)

    # ---- Detail ----
    def _build_detail(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)

        b = QPushButton(" Back to Manga")
        b.setObjectName("secondaryBtn")
        b.setIcon(svg_icon("arrow_left", TEXT, 14))
        b.setFixedWidth(145)
        b.clicked.connect(lambda: self._set_view(0))
        v.addWidget(b)

        card = QFrame()
        card.setObjectName("panel")
        hl = QHBoxLayout(card)
        hl.setContentsMargins(20, 18, 20, 18)
        hl.setSpacing(20)
        self.d_poster = QLabel()
        self.d_poster.setFixedSize(160, 224)
        self.d_poster.setAlignment(Qt.AlignCenter)
        self.d_poster.setStyleSheet(f"background: {GLASS_CARD}; border-radius: 10px;")
        hl.addWidget(self.d_poster)

        mc = QVBoxLayout()
        mc.setSpacing(8)
        self.d_title = QLabel("")
        self.d_title.setWordWrap(True)
        self.d_title.setStyleSheet("background: transparent; font-size: 24px; font-weight: 800;")
        mc.addWidget(self.d_title)
        self.d_meta = QLabel("")
        self.d_meta.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-size: 12px; font-weight: 700;")
        mc.addWidget(self.d_meta)
        self.d_desc = QLabel("")
        self.d_desc.setWordWrap(True)
        self.d_desc.setStyleSheet("background: transparent; color: #DDD8EA; font-size: 12.5px;")
        mc.addWidget(self.d_desc, 1)
        self.d_read_btn = QPushButton(" Start Reading Ch 1")
        self.d_read_btn.setObjectName("primaryBtn")
        self.d_read_btn.setIcon(svg_icon("book", "#120B08", 14))
        self.d_read_btn.setMinimumWidth(190)
        self.d_read_btn.clicked.connect(lambda: self.open_chapter(0) if self.current_chapters else None)
        mc.addWidget(self.d_read_btn, alignment=Qt.AlignLeft)
        hl.addLayout(mc, 1)
        v.addWidget(card)

        ch_bar = QHBoxLayout()
        self.ch_hdr = QLabel("Chapters")
        self.ch_hdr.setProperty("class", "sectionTitle")
        ch_bar.addWidget(self.ch_hdr)
        ch_bar.addStretch(1)
        self.ch_filter = QLineEdit()
        self.ch_filter.setProperty("class", "field")
        self.ch_filter.setPlaceholderText("Filter chapter # or title...")
        self.ch_filter.setFixedWidth(200)
        self.ch_filter.textChanged.connect(self._render_chapters)
        ch_bar.addWidget(self.ch_filter)
        v.addLayout(ch_bar)

        self.ch_status = QLabel("Loading chapters...")
        self.ch_status.setStyleSheet(f"color: {MUTED}; background: transparent;")
        v.addWidget(self.ch_status)

        self.ch_list = QVBoxLayout()
        self.ch_list.setSpacing(6)
        v.addLayout(self.ch_list)
        v.addStretch(1)
        scroll.setWidget(c)
        return scroll

    def open_detail(self, manga: MangaInfo) -> None:
        self.current_manga = manga
        self.current_chapters = []
        self.d_title.setText(manga.title)
        meta = [x for x in [manga.source.title(), str(manga.year) if manga.year else "", manga.status] if x]
        self.d_meta.setText("   ·   ".join(meta))
        self.d_desc.setText(manga.description or "Loading synopsis...")
        self.d_poster.setPixmap(svg_pixmap("book", MUTED, 32))
        self.ch_filter.clear()
        _clear_layout(self.ch_list)
        self.ch_status.setText("Loading full chapter list...")
        self.ch_status.show()
        self._set_view(1)

        if manga.cover_url:
            rc = _Run(_fetch_manga_img, manga.cover_url, manga.source)
            rc.sig.result.connect(lambda d: self.d_poster.setPixmap(_round_cover(d, 160, 224, 10)) if d else None)
            self.pool.start(rc)
        if not manga.description:
            rd = _Run(self.client.get_description, manga)
            rd.sig.result.connect(lambda txt: self.d_desc.setText(txt or "No synopsis available."))
            self.pool.start(rd)

        r = _Run(self.client.get_chapters, manga)
        r.sig.result.connect(self._on_chapters)
        r.sig.error.connect(lambda e: self.ch_status.setText(f"Error loading chapters: {e}"))
        self.pool.start(r)

    def _on_chapters(self, chs: list[ChapterInfo]) -> None:
        self.current_chapters = chs
        self.ch_hdr.setText(f"Chapters ({len(chs)})")
        if chs:
            last = self.store.data.get("manga_progress", {}).get(self.current_manga.id) if self.current_manga else None
            if last:
                self.d_read_btn.setText(f" Resume Ch {last}")
            else:
                self.d_read_btn.setText(f" Read Ch {chs[0].chapter}")
        self._render_chapters()

    def _render_chapters(self) -> None:
        _clear_layout(self.ch_list)
        if not self.current_chapters:
            self.ch_status.setText("No chapters found.")
            self.ch_status.show()
            return
        self.ch_status.hide()
        q = self.ch_filter.text().strip().lower()
        shown = [(i, c) for i, c in enumerate(self.current_chapters) if not q or q in c.chapter.lower() or q in c.title.lower()][:150]
        last_ch = self.store.data.get("manga_progress", {}).get(self.current_manga.id) if self.current_manga else None
        for idx, ch in shown:
            is_last = last_ch == ch.chapter
            row = QFrame()
            row.setObjectName("panel")
            if is_last:
                row.setStyleSheet(f"QFrame#panel {{ background: rgba(24, 34, 30, 232); border: 1px solid {GREEN}; border-radius: 10px; }}")
            row.setFixedHeight(48)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(14, 4, 10, 4)
            t = f"Ch {ch.chapter}" + (f"  ·  {ch.title}" if ch.title else "")
            lbl = QLabel(t)
            lbl.setStyleSheet("background: transparent; font-weight: 700;")
            rl.addWidget(lbl, 1)
            meta_txt = "  ·  ".join([x for x in [f"{ch.pages}p" if ch.pages else "", ch.publish_date, "Last Read" if is_last else ""] if x])
            if meta_txt:
                meta = QLabel(meta_txt)
                meta.setStyleSheet(f"background: transparent; color: {GREEN if is_last else MUTED}; font-size: 11px; font-weight: 600;")
                rl.addWidget(meta)
            rb = QPushButton(" Read")
            rb.setObjectName("primaryBtn")
            rb.setIcon(svg_icon("book", "#120B08", 12))
            rb.setMinimumWidth(94)
            rb.clicked.connect(lambda _=False, i=idx: self.open_chapter(i))
            rl.addWidget(rb)
            db = QPushButton()
            db.setObjectName("secondaryBtn")
            db.setIcon(svg_icon("download", ORANGE, 13))
            db.setToolTip("Download chapter as .CBZ")
            db.setFixedSize(32, 32)
            db.clicked.connect(lambda _=False, ci=ch: self._dl_chapter(ci))
            rl.addWidget(db)
            self.ch_list.addWidget(row)

    def _dl_chapter(self, ch: ChapterInfo) -> None:
        if not self.current_manga:
            return
        title = self.current_manga.title
        self.toast_msg.emit(f"Downloading {title} Ch {ch.chapter} as .CBZ...", False)
        r = _Run(self.client.download_chapter_cbz, title, ch)
        r.sig.result.connect(lambda p: self.toast_msg.emit(f"Saved CBZ: {Path(p).name}", False))
        r.sig.error.connect(lambda e: self.toast_msg.emit(f"Download failed: {e}", True))
        self.pool.start(r)

    # ---- Lag-Free Opaque Reader (batched loading + generation tokens = zero stripes!) ----
    def _build_reader(self) -> QWidget:
        w = QWidget()
        w.setObjectName("readerRoot")
        # SCOPED so child QPushButton#primaryBtn (Next Ch!) keeps its bright orange gradient!
        w.setStyleSheet(f"QWidget#readerRoot {{ background: {READER_BG}; }}")
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 10, 16, 10)
        v.setSpacing(8)

        bar = QHBoxLayout()
        bb = QPushButton(" Chapters")
        bb.setObjectName("secondaryBtn")
        bb.setIcon(svg_icon("arrow_left", TEXT, 13))
        bb.clicked.connect(lambda: (self._cancel_reader(), self._set_view(1)))
        bar.addWidget(bb)

        self.r_title = QLabel("")
        self.r_title.setStyleSheet(f"background: transparent; font-weight: 800; font-size: 14px; color: {TEXT};")
        bar.addWidget(self.r_title, 1)

        self.r_mode = QComboBox()
        self.r_mode.addItems(["Webtoon Scroll", "Single Page"])
        self.r_mode.currentIndexChanged.connect(self._render_reader_pages)
        bar.addWidget(self.r_mode)

        zm = QPushButton("−")
        zm.setObjectName("secondaryBtn")
        zm.setFixedWidth(34)
        zm.clicked.connect(lambda: self._adjust_zoom(-140))
        bar.addWidget(zm)
        zp = QPushButton("+")
        zp.setObjectName("secondaryBtn")
        zp.setFixedWidth(34)
        zp.clicked.connect(lambda: self._adjust_zoom(140))
        bar.addWidget(zp)

        self.r_prev_btn = QPushButton(" Prev Ch")
        self.r_prev_btn.setObjectName("secondaryBtn")
        self.r_prev_btn.clicked.connect(lambda: self.open_chapter(self.current_ch_idx - 1))
        bar.addWidget(self.r_prev_btn)
        self.r_next_btn = QPushButton(" Next Ch")
        self.r_next_btn.setObjectName("primaryBtn")
        self.r_next_btn.clicked.connect(lambda: self.open_chapter(self.current_ch_idx + 1))
        bar.addWidget(self.r_next_btn)
        v.addLayout(bar)

        self.r_status = QLabel("")
        self.r_status.setStyleSheet(f"color: {SAKURA}; font-size: 11.5px; background: transparent;")
        self.r_status.hide()
        v.addWidget(self.r_status)

        self.r_scroll = QScrollArea()
        self.r_scroll.setWidgetResizable(True)
        self.r_scroll.setStyleSheet(f"QScrollArea {{ background: {READER_BG}; border: none; }}")
        self.r_host = QWidget()
        self.r_host.setStyleSheet(f"background: {READER_BG};")
        self.r_lay = QVBoxLayout(self.r_host)
        self.r_lay.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.r_lay.setSpacing(6)
        self.r_scroll.setWidget(self.r_host)
        v.addWidget(self.r_scroll, 1)

        self.sp_row_w = QWidget()
        self.sp_row_w.setStyleSheet(f"background: {READER_BG};")
        sp_bar = QHBoxLayout(self.sp_row_w)
        sp_bar.setContentsMargins(0, 2, 0, 0)
        sp_prev = QPushButton(" Prev Page")
        sp_prev.setObjectName("secondaryBtn")
        sp_prev.clicked.connect(lambda: self._step_page(-1))
        sp_bar.addStretch(1)
        sp_bar.addWidget(sp_prev)
        self.sp_lbl = QLabel("1 / 1")
        self.sp_lbl.setStyleSheet(f"background: transparent; font-weight: 700; padding: 0 12px; color: {TEXT};")
        sp_bar.addWidget(self.sp_lbl)
        sp_next = QPushButton(" Next Page")
        sp_next.setObjectName("primaryBtn")
        sp_next.clicked.connect(lambda: self._step_page(1))
        sp_bar.addWidget(sp_next)
        sp_bar.addStretch(1)
        v.addWidget(self.sp_row_w)
        return w

    def _cancel_reader(self) -> None:
        self._reader_gen += 1
        self._pending_labels = []
        self._loading_batch = False

    def _adjust_zoom(self, delta: int) -> None:
        self.zoom_w = max(460, min(1360, self.zoom_w + delta))
        self._render_reader_pages()

    def _step_page(self, delta: int) -> None:
        if not self.current_pages:
            return
        self.page_idx = max(0, min(len(self.current_pages) - 1, self.page_idx + delta))
        self._render_reader_pages()
        self.r_scroll.verticalScrollBar().setValue(0)

    def open_chapter(self, idx: int) -> None:
        if not self.current_chapters or idx < 0 or idx >= len(self.current_chapters):
            return
        self._cancel_reader()
        gen = self._reader_gen
        self.current_ch_idx = idx
        ch = self.current_chapters[idx]
        self.r_prev_btn.setEnabled(idx > 0)
        self.r_next_btn.setEnabled(idx < len(self.current_chapters) - 1)
        self.current_pages = []
        self.page_idx = 0
        self.r_title.setText(f"{self.current_manga.title if self.current_manga else ''} — Ch {ch.chapter}" + (f": {ch.title}" if ch.title else ""))
        self.r_status.setText("Loading chapter pages...")
        self.r_status.show()
        _clear_layout(self.r_lay)
        self.r_scroll.verticalScrollBar().setValue(0)
        self._set_view(2)
        self.setFocus()

        if self.current_manga:
            self.store.data.setdefault("manga_progress", {})[self.current_manga.id] = ch.chapter
            self.store.save()

        r = _Run(self.client.get_pages, ch)
        r.sig.result.connect(lambda urls: self._on_pages(gen, urls))
        r.sig.error.connect(lambda e: self.r_status.setText(f"Failed to load pages: {e}") if gen == self._reader_gen else None)
        self.pool.start(r)

    def _on_pages(self, gen: int, urls: list[str]) -> None:
        if gen != self._reader_gen:
            return
        self.current_pages = urls
        self.r_status.hide()
        self._render_reader_pages()

    def _render_reader_pages(self) -> None:
        self._cancel_reader()
        gen = self._reader_gen
        _clear_layout(self.r_lay)
        if not self.current_pages:
            return
        single = self.r_mode.currentIndex() == 1
        self.sp_row_w.setVisible(single)
        targets = [self.current_pages[self.page_idx]] if single else self.current_pages
        self.sp_lbl.setText(f"{self.page_idx + 1} / {len(self.current_pages)}")

        self._pending_labels = []
        for i, url in enumerate(targets):
            lbl = QLabel(f"Page {self.page_idx + 1 if single else i + 1} / {len(self.current_pages)}")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet(f"background: #141220; color: {MUTED}; border-radius: 4px;")
            lbl.setFixedSize(self.zoom_w, 260)
            self.r_lay.addWidget(lbl)
            self._pending_labels.append((gen, url, lbl))

        self._pump_next_batch(gen)

    def _pump_next_batch(self, gen: int) -> None:
        """Load 3 pages at a time cleanly so the UI NEVER lags or stripes!"""
        if gen != self._reader_gen or not self._pending_labels:
            self._loading_batch = False
            return
        self._loading_batch = True
        batch = self._pending_labels[:3]
        self._pending_labels = self._pending_labels[3:]
        remaining = [len(batch)]
        src = self.current_chapters[self.current_ch_idx].source if self.current_chapters else "weebcentral"

        def _done_one(data, target_lbl: QLabel, target_gen: int) -> None:
            if target_gen == self._reader_gen and data and target_lbl.parent():
                pm = _decode_pm(data)
                if not pm.isNull():
                    scaled = pm.scaledToWidth(self.zoom_w, Qt.SmoothTransformation)
                    target_lbl.setPixmap(scaled)
                    target_lbl.setFixedSize(scaled.width(), scaled.height())
            remaining[0] -= 1
            if remaining[0] == 0 and target_gen == self._reader_gen:
                QTimer.singleShot(20, lambda: self._pump_next_batch(target_gen))

        for _, url, lbl in batch:
            r = _Run(_fetch_manga_img, url, src)
            r.sig.result.connect(lambda d, tl=lbl, g=gen: _done_one(d, tl, g))
            r.sig.error.connect(lambda _e, tl=lbl, g=gen: _done_one(None, tl, g))
            self.pool.start(r)

    def keyPressEvent(self, event) -> None:
        if self.stack.currentIndex() == 2:
            k = event.key()
            if k == Qt.Key_Escape:
                self._cancel_reader()
                self._set_view(1)
                return
            if k == Qt.Key_Right and self.r_mode.currentIndex() == 1:
                self._step_page(1)
                return
            if k == Qt.Key_Left and self.r_mode.currentIndex() == 1:
                self._step_page(-1)
                return
            if k in (Qt.Key_Plus, Qt.Key_Equal):
                self._adjust_zoom(140)
                return
            if k == Qt.Key_Minus:
                self._adjust_zoom(-140)
                return
        super().keyPressEvent(event)
