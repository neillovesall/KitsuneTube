"""Manga client & built-in reader for KitsuneTube (manga-cli style powered by MangaDex API)."""
from __future__ import annotations

import io
import os
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import requests
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from api import CACHE_DIR, LibraryStore, USER_AGENT, sanitize_filename
from icons import svg_icon, svg_pixmap


def _fetch_mdx_bytes(url: str) -> Optional[bytes]:
    """Fetch MangaDex cover/page images with proper Referer (anilist.co Referer is blocked by MangaDex!)."""
    if not url:
        return None
    import hashlib
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    ext = Path(url.split("?")[0]).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    cp = CACHE_DIR / f"mdx_{digest}{ext}"
    if cp.exists() and cp.stat().st_size > 200:
        try:
            raw = cp.read_bytes()
            if not raw[:40].lstrip().lower().startswith((b"<!doctype", b"<html")):
                return raw
            cp.unlink(missing_ok=True)
        except Exception:
            pass
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "KitsuneTube/1.1"},
            timeout=15,
        )
        ct = (r.headers.get("Content-Type") or "").lower()
        if r.status_code == 200 and r.content and len(r.content) > 200 and "image" in ct:
            cp.write_bytes(r.content)
            return r.content
    except Exception:
        pass
    return None

MANGADEX_API = "https://api.mangadex.org"
MANGADEX_COVERS = "https://uploads.mangadex.org/covers"
DEFAULT_MANGA_DIR = Path.home() / "Videos" / "KitsuneTube" / "Manga"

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
GREEN = "#39D282"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class MangaInfo:
    id: str
    title: str
    description: str = ""
    status: str = ""
    year: Optional[int] = None
    cover_url: str = ""
    tags: tuple[str, ...] = ()
    content_rating: str = "safe"


@dataclass
class ChapterInfo:
    id: str
    chapter: str
    title: str = ""
    volume: str = ""
    pages: int = 0
    group: str = ""
    publish_date: str = ""


# ---------------------------------------------------------------------------
# MangaDex Client (zero-auth, fast, no Cloudflare)
# ---------------------------------------------------------------------------

class MangaDexClient:
    def __init__(self, settings: Optional[dict] = None) -> None:
        self.settings = settings or {}
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": f"KitsuneTube/1.1 {USER_AGENT}"})

    def _get_json(self, path: str, params: Optional[dict] = None, timeout: int = 12) -> dict:
        proxy = (self.settings.get("proxy_url") or "").strip()
        verify = bool(self.settings.get("verify_ssl", True))
        proxies = {"http": proxy, "https": proxy} if proxy else None
        r = self.session.get(f"{MANGADEX_API}{path}", params=params, timeout=timeout, proxies=proxies, verify=verify)
        r.raise_for_status()
        return r.json()

    def _parse_manga(self, m: dict) -> MangaInfo:
        attrs = m.get("attributes") or {}
        titles = attrs.get("title") or {}
        title = titles.get("en") or titles.get("ja-ro") or next(iter(titles.values()), "Untitled Manga")
        descs = attrs.get("description") or {}
        desc = descs.get("en") or next(iter(descs.values()), "")
        desc = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", desc).strip()
        cov_file = ""
        for rel in m.get("relationships") or []:
            if rel.get("type") == "cover_art" and isinstance(rel.get("attributes"), dict):
                cov_file = rel["attributes"].get("fileName") or ""
                break
        cov_url = f"{MANGADEX_COVERS}/{m['id']}/{cov_file}.256.jpg" if cov_file else ""
        tags = tuple(
            t.get("attributes", {}).get("name", {}).get("en", "")
            for t in (attrs.get("tags") or [])[:5]
            if t.get("attributes", {}).get("name", {}).get("en")
        )
        return MangaInfo(
            id=m["id"],
            title=title,
            description=desc,
            status=(attrs.get("status") or "").capitalize(),
            year=attrs.get("year"),
            cover_url=cov_url,
            tags=tags,
            content_rating=attrs.get("contentRating") or "safe",
        )

    def search(self, query: str, limit: int = 24) -> list[MangaInfo]:
        params = {
            "title": query.strip(),
            "limit": limit,
            "includes[]": ["cover_art"],
            "contentRating[]": ["safe", "suggestive"],
            "order[relevance]": "desc",
        }
        data = self._get_json("/manga", params=params).get("data") or []
        return [self._parse_manga(m) for m in data]

    def trending(self, limit: int = 24) -> list[MangaInfo]:
        params = {
            "limit": limit,
            "includes[]": ["cover_art"],
            "contentRating[]": ["safe", "suggestive"],
            "order[followedCount]": "desc",
            "availableTranslatedLanguage[]": ["en"],
        }
        data = self._get_json("/manga", params=params).get("data") or []
        return [self._parse_manga(m) for m in data]

    def get_chapters(self, manga_id: str, max_items: int = 400) -> list[ChapterInfo]:
        seen_ch: dict[str, ChapterInfo] = {}
        offset = 0
        while offset < max_items:
            params = {
                "translatedLanguage[]": ["en"],
                "order[chapter]": "asc",
                "limit": 100,
                "offset": offset,
                "includes[]": ["scanlation_group"],
            }
            res = self._get_json(f"/manga/{manga_id}/feed", params=params)
            batch = res.get("data") or []
            if not batch:
                break
            for c in batch:
                attrs = c.get("attributes") or {}
                pages = int(attrs.get("pages") or 0)
                if pages <= 0:
                    continue
                ch_num = str(attrs.get("chapter") or "0")
                grp = ""
                for rel in c.get("relationships") or []:
                    if rel.get("type") == "scanlation_group" and isinstance(rel.get("attributes"), dict):
                        grp = rel["attributes"].get("name") or ""
                        break
                info = ChapterInfo(
                    id=c["id"],
                    chapter=ch_num,
                    title=attrs.get("title") or "",
                    volume=str(attrs.get("volume") or ""),
                    pages=pages,
                    group=grp,
                    publish_date=(attrs.get("publishAt") or "")[:10],
                )
                # Deduplicate chapters keeping the one with most pages
                if ch_num not in seen_ch or pages > seen_ch[ch_num].pages:
                    seen_ch[ch_num] = info
            if len(batch) < 100:
                break
            offset += 100

        def _sort_key(ci: ChapterInfo) -> float:
            try:
                return float(ci.chapter)
            except Exception:
                return 99999.0

        return sorted(seen_ch.values(), key=_sort_key)

    def get_chapter_pages(self, chapter_id: str, data_saver: bool = False) -> list[str]:
        res = self._get_json(f"/at-home/server/{chapter_id}")
        base = res.get("baseUrl") or ""
        ch = res.get("chapter") or {}
        ch_hash = ch.get("hash") or ""
        files = ch.get("dataSaver" if data_saver else "data") or ch.get("data") or []
        folder = "data-saver" if data_saver and ch.get("dataSaver") else "data"
        return [f"{base}/{folder}/{ch_hash}/{fn}" for fn in files]

    def download_chapter_cbz(
        self,
        manga_title: str,
        chapter: ChapterInfo,
        out_root: Path = DEFAULT_MANGA_DIR,
        progress_cb: Optional[Callable[[float, str], None]] = None,
    ) -> str:
        pages = self.get_chapter_pages(chapter.id)
        if not pages:
            raise RuntimeError("No pages returned for this chapter.")
        folder = out_root / sanitize_filename(manga_title)
        folder.mkdir(parents=True, exist_ok=True)
        cbz_name = sanitize_filename(f"{manga_title} - Ch {chapter.chapter}") + ".cbz"
        cbz_path = folder / cbz_name
        results: dict[int, tuple[str, bytes]] = {}
        done = 0
        total = len(pages)

        def _dl(item: tuple[int, str]) -> tuple[int, str, bytes]:
            idx, url = item
            r = requests.get(url, headers={"User-Agent": "KitsuneTube/1.1"}, timeout=20)
            r.raise_for_status()
            ext = Path(url).suffix or ".jpg"
            return idx, f"{idx + 1:03d}{ext}", r.content

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_dl, (i, u)) for i, u in enumerate(pages)]
            for fut in as_completed(futs):
                idx, fname, raw = fut.result()
                results[idx] = (fname, raw)
                done += 1
                if progress_cb:
                    progress_cb(done / total, f"Ch {chapter.chapter}: {done}/{total} pages")

        with zipfile.ZipFile(cbz_path, "w", zipfile.ZIP_STORED) as zf:
            for idx in range(total):
                fname, raw = results[idx]
                zf.writestr(fname, raw)
        return str(cbz_path)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _Sig(QObject):
    result = Signal(object)
    error = Signal(str)
    progress = Signal(float, str)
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


class _MangaCard(QFrame):
    clicked = Signal(object)

    def __init__(self, manga: MangaInfo, pool: QThreadPool):
        super().__init__()
        self.manga = manga
        self.setObjectName("mangaCard")
        self.setFixedSize(192, 316)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(f"QFrame#mangaCard {{ background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 8)
        lay.setSpacing(5)

        self.img = QLabel()
        self.img.setFixedSize(180, 240)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet(f"background: {GLASS_PANEL}; border-radius: 9px;")
        self.img.setPixmap(svg_pixmap("book", MUTED, 28))
        lay.addWidget(self.img)

        badge = QLabel("MANGA", self.img)
        badge.move(7, 7)
        badge.setStyleSheet(
            f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CRIMSON}, stop:1 {ORANGE});"
            "color: #FFFFFF; border-radius: 5px; padding: 2px 6px; font-size: 9px; font-weight: 800;"
        )
        badge.adjustSize()

        fm = QFontMetrics(QFont("Outfit", 10, QFont.Bold))
        tl = QLabel(fm.elidedText(manga.title, Qt.ElideRight, 174))
        tl.setFixedHeight(26)
        tl.setStyleSheet("background: transparent; color: #F8F6FC; font-size: 12px; font-weight: 700;")
        lay.addWidget(tl)

        meta = "  ·  ".join([x for x in [str(manga.year) if manga.year else "", manga.status] if x]) or "Manga"
        ml = QLabel(meta)
        ml.setStyleSheet(f"background: transparent; color: {SAKURA}; font-size: 10.5px; font-weight: 600;")
        lay.addWidget(ml)

        if manga.cover_url:
            r = _Run(_fetch_mdx_bytes, manga.cover_url)
            r.sig.result.connect(lambda d: self.img.setPixmap(_round_cover(d, 180, 240, 9)) if d else None)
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
# Manga Hub Page (Browse + Detail + Built-In Webtoon/Page Reader)
# ---------------------------------------------------------------------------

class MangaPage(QWidget):
    toast_msg = Signal(str, bool)

    def __init__(self, store: LibraryStore, pool: QThreadPool, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.store = store
        self.pool = pool
        self.client = MangaDexClient(store.settings)
        self._loaded_initial = False
        self.current_manga: Optional[MangaInfo] = None
        self.current_chapters: list[ChapterInfo] = []
        self.current_ch_idx: int = 0
        self.current_pages: list[str] = []
        self.page_idx: int = 0
        self.zoom_w: int = 860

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

    # ---- Browse view ----
    def _build_browse(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)

        top = QHBoxLayout()
        h = QLabel("Manga Hub")
        h.setProperty("class", "sectionTitle")
        top.addWidget(h)
        jp = QLabel("漫画 · manga-cli")
        jp.setProperty("class", "sectionJp")
        top.addWidget(jp)
        top.addStretch(1)
        attr = QLabel("Powered by MangaDex")
        attr.setObjectName("attributionBadge")
        top.addWidget(attr)
        v.addLayout(top)

        srow = QHBoxLayout()
        self.m_search = QLineEdit()
        self.m_search.setObjectName("searchInput")
        self.m_search.setClearButtonEnabled(True)
        self.m_search.setPlaceholderText("Search manga (e.g. Berserk, Kaguya-sama, Frieren, Chainsaw Man)...")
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
        tbtn.clicked.connect(self._load_trending)
        srow.addWidget(tbtn)
        v.addLayout(srow)

        self.m_status = QLabel("Loading popular manga...")
        self.m_status.setStyleSheet(f"color: {MUTED}; background: transparent;")
        v.addWidget(self.m_status)

        gh = QWidget()
        self.m_grid = QGridLayout(gh)
        self.m_grid.setSpacing(16)
        self.m_grid.setContentsMargins(0, 0, 0, 0)
        self.m_grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        v.addWidget(gh)
        v.addStretch(1)
        scroll.setWidget(c)
        return scroll

    def _load_trending(self) -> None:
        self.m_status.setText("Loading popular manga from MangaDex...")
        self.m_status.show()
        r = _Run(self.client.trending)
        r.sig.result.connect(self._on_manga_list)
        r.sig.error.connect(lambda e: self.m_status.setText(f"Manga error: {e}"))
        self.pool.start(r)

    def _do_search(self) -> None:
        q = self.m_search.text().strip()
        if not q:
            self._load_trending()
            return
        self.m_status.setText(f'Searching manga for "{q}"...')
        self.m_status.show()
        r = _Run(self.client.search, q)
        r.sig.result.connect(self._on_manga_list)
        r.sig.error.connect(lambda e: self.m_status.setText(f"Manga search error: {e}"))
        self.pool.start(r)

    def _on_manga_list(self, items: list[MangaInfo]) -> None:
        _clear_layout(self.m_grid)
        if not items:
            self.m_status.setText("No manga found.")
            self.m_status.show()
            return
        self.m_status.hide()
        cols = max(3, (max(1000, self.width()) - 60) // 210)
        for i, m in enumerate(items):
            card = _MangaCard(m, self.pool)
            card.clicked.connect(self.open_detail)
            self.m_grid.addWidget(card, i // cols, i % cols)

    # ---- Detail view ----
    def _build_detail(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 16, 24, 24)
        v.setSpacing(14)

        b = QPushButton(" Back to Manga")
        b.setObjectName("secondaryBtn")
        b.setIcon(svg_icon("arrow_left", TEXT, 14))
        b.setFixedWidth(140)
        b.clicked.connect(lambda: self.stack.setCurrentIndex(0))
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
        self.d_read_btn.setFixedWidth(190)
        self.d_read_btn.clicked.connect(lambda: self.open_chapter(0) if self.current_chapters else None)
        mc.addWidget(self.d_read_btn)
        hl.addLayout(mc, 1)
        v.addWidget(card)

        ch_bar = QHBoxLayout()
        cl = QLabel("English Chapters")
        cl.setProperty("class", "sectionTitle")
        ch_bar.addWidget(cl)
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
        meta = [x for x in [str(manga.year) if manga.year else "", manga.status, " · ".join(manga.tags[:4])] if x]
        self.d_meta.setText("   ·   ".join(meta))
        self.d_desc.setText(manga.description or "No description available.")
        self.d_poster.setPixmap(svg_pixmap("book", MUTED, 32))
        self.ch_filter.clear()
        _clear_layout(self.ch_list)
        self.ch_status.setText("Loading English chapters from MangaDex...")
        self.ch_status.show()
        self.stack.setCurrentIndex(1)

        if manga.cover_url:
            rc = _Run(_fetch_mdx_bytes, manga.cover_url)
            rc.sig.result.connect(lambda d: self.d_poster.setPixmap(_round_cover(d, 160, 224, 10)) if d else None)
            self.pool.start(rc)

        r = _Run(self.client.get_chapters, manga.id)
        r.sig.result.connect(self._on_chapters)
        r.sig.error.connect(lambda e: self.ch_status.setText(f"Error loading chapters: {e}"))
        self.pool.start(r)

    def _on_chapters(self, chs: list[ChapterInfo]) -> None:
        self.current_chapters = chs
        if chs:
            self.d_read_btn.setText(f" Read Ch {chs[0].chapter}")
        self._render_chapters()

    def _render_chapters(self) -> None:
        _clear_layout(self.ch_list)
        if not self.current_chapters:
            self.ch_status.setText("No English chapters found on MangaDex.")
            self.ch_status.show()
            return
        self.ch_status.hide()
        q = self.ch_filter.text().strip().lower()
        shown = [(i, c) for i, c in enumerate(self.current_chapters) if not q or q in c.chapter.lower() or q in c.title.lower()][:120]
        for idx, ch in shown:
            row = QFrame()
            row.setObjectName("panel")
            row.setFixedHeight(48)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(14, 4, 10, 4)
            t = f"Ch {ch.chapter}" + (f"  ·  {ch.title}" if ch.title else "")
            lbl = QLabel(t)
            lbl.setStyleSheet("background: transparent; font-weight: 700;")
            rl.addWidget(lbl, 1)
            meta = QLabel(f"{ch.pages}p  ·  {ch.publish_date}")
            meta.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11px;")
            rl.addWidget(meta)
            rb = QPushButton(" Read")
            rb.setObjectName("primaryBtn")
            rb.setIcon(svg_icon("book", "#120B08", 12))
            rb.setFixedWidth(78)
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
        r.sig.error.connect(lambda e: self.toast_msg.emit(f"Chapter download failed: {e}", True))
        self.pool.start(r)

    # ---- Built-in Reader (Vertical Webtoon + Single Page) ----
    def _build_reader(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 10, 16, 10)
        v.setSpacing(8)

        bar = QHBoxLayout()
        bb = QPushButton(" Chapters")
        bb.setObjectName("secondaryBtn")
        bb.setIcon(svg_icon("arrow_left", TEXT, 13))
        bb.clicked.connect(lambda: self.stack.setCurrentIndex(1))
        bar.addWidget(bb)

        self.r_title = QLabel("")
        self.r_title.setStyleSheet("background: transparent; font-weight: 800; font-size: 14px;")
        bar.addWidget(self.r_title, 1)

        self.r_mode = QComboBox()
        self.r_mode.addItems(["Webtoon Scroll", "Single Page"])
        self.r_mode.currentIndexChanged.connect(self._render_reader_pages)
        bar.addWidget(self.r_mode)

        zm = QPushButton("−")
        zm.setObjectName("secondaryBtn")
        zm.setFixedWidth(32)
        zm.clicked.connect(lambda: self._adjust_zoom(-140))
        bar.addWidget(zm)
        zp = QPushButton("+")
        zp.setObjectName("secondaryBtn")
        zp.setFixedWidth(32)
        zp.clicked.connect(lambda: self._adjust_zoom(140))
        bar.addWidget(zp)

        prev_c = QPushButton(" Prev Ch")
        prev_c.setObjectName("secondaryBtn")
        prev_c.clicked.connect(lambda: self.open_chapter(self.current_ch_idx - 1))
        bar.addWidget(prev_c)
        next_c = QPushButton(" Next Ch")
        next_c.setObjectName("primaryBtn")
        next_c.clicked.connect(lambda: self.open_chapter(self.current_ch_idx + 1))
        bar.addWidget(next_c)
        v.addLayout(bar)

        self.r_status = QLabel("")
        self.r_status.setStyleSheet(f"color: {SAKURA}; font-size: 11.5px; background: transparent;")
        self.r_status.hide()
        v.addWidget(self.r_status)

        self.r_scroll = QScrollArea()
        self.r_scroll.setWidgetResizable(True)
        self.r_host = QWidget()
        self.r_lay = QVBoxLayout(self.r_host)
        self.r_lay.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.r_lay.setSpacing(6)
        self.r_scroll.setWidget(self.r_host)
        v.addWidget(self.r_scroll, 1)

        # Single-page controls footer
        self.sp_bar = QHBoxLayout()
        sp_prev = QPushButton(" Prev Page")
        sp_prev.setObjectName("secondaryBtn")
        sp_prev.clicked.connect(lambda: self._step_page(-1))
        self.sp_bar.addStretch(1)
        self.sp_bar.addWidget(sp_prev)
        self.sp_lbl = QLabel("1 / 1")
        self.sp_lbl.setStyleSheet("background: transparent; font-weight: 700; padding: 0 12px;")
        self.sp_bar.addWidget(self.sp_lbl)
        sp_next = QPushButton(" Next Page")
        sp_next.setObjectName("primaryBtn")
        sp_next.clicked.connect(lambda: self._step_page(1))
        self.sp_bar.addWidget(sp_next)
        self.sp_bar.addStretch(1)
        v.addLayout(self.sp_bar)
        return w

    def _adjust_zoom(self, delta: int) -> None:
        self.zoom_w = max(460, min(1400, self.zoom_w + delta))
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
        self.current_ch_idx = idx
        ch = self.current_chapters[idx]
        self.current_pages = []
        self.page_idx = 0
        self.r_title.setText(f"{self.current_manga.title if self.current_manga else ''} — Ch {ch.chapter}" + (f": {ch.title}" if ch.title else ""))
        self.r_status.setText("Loading chapter pages...")
        self.r_status.show()
        _clear_layout(self.r_lay)
        self.stack.setCurrentIndex(2)

        r = _Run(self.client.get_chapter_pages, ch.id)
        r.sig.result.connect(self._on_pages)
        r.sig.error.connect(lambda e: self.r_status.setText(f"Failed to load pages: {e}"))
        self.pool.start(r)

    def _on_pages(self, urls: list[str]) -> None:
        self.current_pages = urls
        self.r_status.hide()
        self._render_reader_pages()

    def _render_reader_pages(self) -> None:
        _clear_layout(self.r_lay)
        if not self.current_pages:
            return
        single = self.r_mode.currentIndex() == 1
        targets = [self.current_pages[self.page_idx]] if single else self.current_pages
        self.sp_lbl.setText(f"{self.page_idx + 1} / {len(self.current_pages)}")

        for i, url in enumerate(targets):
            lbl = QLabel(f"Loading page {self.page_idx + 1 if single else i + 1}...")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet(f"background: {GLASS_PANEL}; color: {MUTED}; min-height: 220px; border-radius: 6px;")
            lbl.setFixedWidth(self.zoom_w)
            self.r_lay.addWidget(lbl)

            r = _Run(_fetch_mdx_bytes, url)
            def _set(data, target_lbl=lbl):
                if not data or not target_lbl.parent():
                    return
                pm = _decode_pm(data)
                if not pm.isNull():
                    scaled = pm.scaledToWidth(self.zoom_w, Qt.SmoothTransformation)
                    target_lbl.setPixmap(scaled)
                    target_lbl.setMinimumHeight(0)
                    target_lbl.setFixedHeight(scaled.height())
            r.sig.result.connect(_set)
            self.pool.start(r)
