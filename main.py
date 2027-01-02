"""KitsuneTube — Twilight Japanese Anime Streaming Hub powered by ani-cli (miruro.cx)."""
from __future__ import annotations

import io
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from api import (
    DEFAULT_MIRURO_BASE,
    TRUSTSTORE_ACTIVE,
    WATCHLIST_STATUSES,
    AiringEntry,
    AnimeInfo,
    EpisodeInfo,
    FirewallBlockError,
    LibraryStore,
    MiruroClient,
    StreamOption,
    clear_image_cache,
    download_stream,
    fetch_image_bytes,
    find_ffmpeg,
    group_franchises,
    launch_local_file,
    launch_player,
    reset_image_session,
    sanitize_filename,
)
from icons import svg_icon, svg_pixmap
from manga import MangaPage
from player import NativePlayerWidget

# ---------------------------------------------------------------------------
# Resource resolution (works both in dev & PyInstaller --onefile)
# ---------------------------------------------------------------------------

def _open_folder(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _reveal_file(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", path])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", str(Path(path).parent)])


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    p = base / rel
    return p if p.exists() else Path(__file__).parent / rel


# ---------------------------------------------------------------------------
# Palette — Twilight Indigo / Sakura Rose / Vermilion Orange
# ---------------------------------------------------------------------------
BG_SOLID = "#090812"
GLASS_SIDEBAR = "rgba(11, 9, 20, 222)"
GLASS_TOP = "rgba(13, 10, 22, 228)"
GLASS_PANEL = "rgba(17, 14, 28, 232)"
GLASS_CARD = "rgba(21, 17, 34, 236)"
GLASS_CARD_HOVER = "rgba(33, 27, 52, 245)"
ORANGE = "#F47521"
ORANGE_LIGHT = "#FFA14E"
SAKURA = "#FF99B8"
SAKURA_SOFT = "#FFC2D4"
CRIMSON = "#FF4F79"
ORANGE_DIM = "rgba(244, 117, 33, 42)"
TEXT = "#F8F6FC"
MUTED = "#A7A2BA"
BORDER = "rgba(255, 194, 212, 34)"
GREEN = "#39D282"
RED = "#FF5C6C"

GENRES = ["", "Action", "Adventure", "Fantasy", "Sci-Fi", "Romance", "Comedy", "Mystery", "Slice of Life", "Drama", "Supernatural"]
RETENTION_OPTIONS = [
    ("Never delete", 0),
    ("Delete after 3 days", 3),
    ("Delete after 7 days", 7),
    ("Delete after 30 days", 30),
]

FONT_BODY = "Outfit"
FONT_DISPLAY = "Space Grotesk"
FONT_JP = "Zen Kaku Gothic New"


def load_bundled_fonts() -> None:
    global FONT_BODY, FONT_DISPLAY, FONT_JP
    for fname, fallback in (
        ("assets/fonts/Outfit.ttf", "Segoe UI"),
        ("assets/fonts/SpaceGrotesk.ttf", "Segoe UI"),
        ("assets/fonts/ZenKakuGothicNew-Medium.ttf", "Yu Gothic UI"),
    ):
        fp = resource_path(fname)
        if fp.exists():
            fid = QFontDatabase.addApplicationFont(str(fp))
            if fid != -1:
                fams = QFontDatabase.applicationFontFamilies(fid)
                if fams:
                    if "Outfit" in fname:
                        FONT_BODY = fams[0]
                    elif "Space" in fname:
                        FONT_DISPLAY = fams[0]
                    elif "Zen" in fname:
                        FONT_JP = fams[0]
                    continue
        if "Outfit" in fname:
            FONT_BODY = fallback
        elif "Space" in fname:
            FONT_DISPLAY = fallback
        elif "Zen" in fname:
            FONT_JP = fallback


def build_qss() -> str:
    return f"""
QWidget {{
    background-color: transparent;
    color: {TEXT};
    font-family: "{FONT_BODY}", "Segoe UI", sans-serif;
    font-size: 13px;
}}
QMainWindow {{
    background-color: {BG_SOLID};
}}
QFrame#sidebar {{
    background-color: {GLASS_SIDEBAR};
    border-right: 1px solid {BORDER};
}}
QFrame#topbar {{
    background-color: {GLASS_TOP};
    border-bottom: 1px solid {BORDER};
}}
QLabel#brandTitle {{
    font-family: "{FONT_DISPLAY}", "{FONT_BODY}", sans-serif;
    color: {TEXT};
    font-size: 20px;
    font-weight: 800;
    letter-spacing: -0.4px;
    background: transparent;
}}
QLabel#brandSub {{
    font-family: "{FONT_JP}", "{FONT_BODY}", sans-serif;
    color: {SAKURA};
    font-size: 10px;
    letter-spacing: 1px;
    background: transparent;
}}
QPushButton.navBtn {{
    background: transparent;
    color: {MUTED};
    border: none;
    border-left: 3px solid transparent;
    border-radius: 10px;
    padding: 9px 12px;
    text-align: left;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton.navBtn:hover {{
    background: rgba(255, 194, 212, 18);
    color: {TEXT};
}}
QPushButton.navBtn[active="true"] {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(255,79,121,46), stop:1 rgba(244,117,33,12));
    color: {TEXT};
    border-left: 3px solid {ORANGE};
    font-weight: 700;
}}
QLineEdit#searchInput {{
    background: rgba(16, 13, 28, 225);
    border: 1px solid rgba(255, 194, 212, 48);
    border-radius: 20px;
    padding: 8px 16px;
    font-size: 13.5px;
    color: {TEXT};
}}
QLineEdit#searchInput:focus {{ border: 1.5px solid {ORANGE}; }}
QLineEdit.field {{
    background: rgba(14, 11, 24, 230);
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 7px 11px;
    color: {TEXT};
}}
QLineEdit.field:focus {{ border: 1px solid {ORANGE}; }}
QPushButton#primaryBtn {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {ORANGE}, stop:1 {ORANGE_LIGHT});
    color: #120B08;
    border: none;
    border-radius: 10px;
    padding: 9px 18px;
    font-family: "{FONT_DISPLAY}", "{FONT_BODY}", sans-serif;
    font-weight: 800;
    font-size: 13px;
}}
QPushButton#primaryBtn:hover {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {ORANGE_LIGHT}, stop:1 #FFC27A);
}}
QPushButton#primaryBtn:disabled {{
    background: rgba(60, 52, 80, 180);
    color: {MUTED};
}}
QPushButton#secondaryBtn {{
    background: rgba(28, 23, 44, 215);
    color: {TEXT};
    border: 1px solid rgba(255, 194, 212, 42);
    border-radius: 9px;
    padding: 8px 13px;
    font-weight: 600;
    font-size: 12.2px;
}}
QPushButton#secondaryBtn:hover {{
    background: rgba(42, 34, 66, 235);
    border-color: {ORANGE};
}}
QPushButton#dangerBtn {{
    background: rgba(64, 20, 32, 220);
    color: #FF99AA;
    border: 1px solid rgba(255, 92, 108, 90);
    border-radius: 9px;
    padding: 7px 12px;
    font-weight: 600;
    font-size: 12px;
}}
QPushButton#dangerBtn:hover {{ background: rgba(95, 25, 42, 240); border-color: {RED}; }}
QPushButton.chipBtn {{
    background: rgba(22, 18, 36, 205);
    color: {MUTED};
    border: 1px solid {BORDER};
    border-radius: 14px;
    padding: 4px 12px;
    font-size: 11.5px;
    font-weight: 600;
}}
QPushButton.chipBtn:hover {{ color: {TEXT}; border-color: {SAKURA}; }}
QPushButton.chipBtn[active="true"] {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CRIMSON}, stop:1 {ORANGE});
    color: #FFFFFF;
    border: 1px solid transparent;
    font-weight: 700;
}}
QComboBox {{
    background: rgba(24, 20, 38, 225);
    color: {TEXT};
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 6px 10px;
    min-width: 90px;
}}
QComboBox:hover {{ border-color: {ORANGE}; }}
QComboBox::drop-down {{ border: none; }}
QComboBox QAbstractItemView {{
    background: #171326;
    color: {TEXT};
    border: 1px solid {BORDER};
    selection-background-color: {ORANGE};
    selection-color: #120B08;
}}
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: rgba(255, 194, 212, 65); border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {ORANGE}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 1px; }}
QScrollBar::handle:horizontal {{ background: rgba(255, 194, 212, 65); border-radius: 3px; min-width: 30px; }}
QScrollBar::handle:horizontal:hover {{ background: {SAKURA}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QProgressBar#topLoader {{ background: transparent; border: none; height: 3px; }}
QProgressBar#topLoader::chunk {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CRIMSON}, stop:0.5 {ORANGE}, stop:1 {SAKURA});
}}
QProgressBar.dlBar {{
    background: rgba(10, 8, 18, 220);
    border: 1px solid {BORDER};
    border-radius: 5px;
    height: 9px;
    text-align: center;
    font-size: 9.5px;
}}
QProgressBar.dlBar::chunk {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {ORANGE}, stop:1 {SAKURA});
    border-radius: 4px;
}}
QProgressBar.miniBar {{ background: rgba(255,255,255,30); border: none; border-radius: 2px; height: 4px; }}
QProgressBar.miniBar::chunk {{ background: {ORANGE}; border-radius: 2px; }}
QFrame#panel, QFrame#seriesCard {{
    background: {GLASS_PANEL};
    border: 1px solid {BORDER};
    border-radius: 13px;
}}
QFrame#seriesCard:hover {{ border-color: {ORANGE}; }}
QFrame#epRow {{
    background: {GLASS_PANEL};
    border: 1px solid {BORDER};
    border-radius: 12px;
}}
QFrame#epRow:hover {{
    background: {GLASS_CARD_HOVER};
    border-color: {ORANGE};
}}
QFrame#epRowWatched {{
    background: rgba(18, 26, 28, 210);
    border: 1px solid rgba(57, 210, 130, 110);
    border-radius: 12px;
}}
QLabel#attributionBadge {{
    background: rgba(24, 20, 42, 220);
    color: {SAKURA_SOFT};
    border: 1px solid rgba(255, 153, 184, 70);
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 10.5px;
    font-weight: 700;
}}
QLabel.sectionTitle {{
    font-family: "{FONT_DISPLAY}", "{FONT_BODY}", sans-serif;
    font-size: 19px;
    font-weight: 800;
    color: {TEXT};
    background: transparent;
}}
QLabel.sectionJp {{
    font-family: "{FONT_JP}", "{FONT_BODY}", sans-serif;
    font-size: 11px;
    font-weight: 600;
    color: {SAKURA};
    background: transparent;
    padding-left: 6px;
}}
QMessageBox, QInputDialog, QDialog {{
    background-color: #161224;
    color: {TEXT};
}}
"""


# ---------------------------------------------------------------------------
# Background Worker (GUI-thread release prevents silent signal drop!)
# ---------------------------------------------------------------------------

class WorkerSignals(QObject):
    result = Signal(object)
    error = Signal(str)
    progress = Signal(float, str)
    finished = Signal()


_ACTIVE_WORKERS: set = set()


class Worker(QRunnable):
    def __init__(self, fn: Callable, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()
        _ACTIVE_WORKERS.add(self)
        self.signals.finished.connect(self._release, Qt.QueuedConnection)

    def _release(self) -> None:
        _ACTIVE_WORKERS.discard(self)

    def run(self) -> None:
        try:
            self.signals.result.emit(self.fn(*self.args, **self.kwargs))
        except Exception as exc:
            self.signals.error.emit(str(exc))
        finally:
            self.signals.finished.emit()


# ---------------------------------------------------------------------------
# Image Helpers
# ---------------------------------------------------------------------------

def load_app_icon_pixmap(size: int = 64) -> QPixmap:
    for rel in ("assets/kitsunetube_icon.png", "kitsunetube.ico"):
        fp = resource_path(rel)
        if fp.exists():
            pm = QPixmap(str(fp))
            if not pm.isNull():
                scaled = pm.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                out = QPixmap(size, size)
                out.fill(Qt.transparent)
                p = QPainter(out)
                p.setRenderHint(QPainter.Antialiasing)
                path = QPainterPath()
                path.addRoundedRect(0, 0, size, size, max(6, size // 4), max(6, size // 4))
                p.setClipPath(path)
                p.drawPixmap(0, 0, scaled)
                p.end()
                return out
    return svg_pixmap("logo", ORANGE, size)


def decode_pixmap(raw: bytes) -> QPixmap:
    pm = QPixmap()
    if pm.loadFromData(raw) and not pm.isNull():
        return pm
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
        qimg = QImage(im.tobytes("raw", "RGBA"), im.width, im.height, im.width * 4, QImage.Format_RGBA8888).copy()
        return QPixmap.fromImage(qimg)
    except Exception:
        return QPixmap()


def rounded_cover_pixmap(raw: bytes, width: int, height: int, radius: int = 10, bottom_scrim: bool = False) -> QPixmap:
    src = decode_pixmap(raw)
    if src.isNull():
        return QPixmap()
    scaled = src.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (scaled.width() - width) // 2)
    y = max(0, (scaled.height() - height) // 2)
    cropped = scaled.copy(x, y, width, height)
    out = QPixmap(width, height)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, width, height, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    if bottom_scrim:
        grad = QLinearGradient(0, height * 0.55, 0, height)
        grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        grad.setColorAt(1.0, QColor(9, 8, 18, 228))
        p.fillRect(0, 0, width, height, grad)
    p.end()
    return out


def elide_two_lines(text: str, font: QFont, width: int) -> str:
    """Cleanly wrap & elide text to at most 2 lines — zero vertical/horizontal clipping."""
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


def clear_layout(lay) -> None:
    """Safely remove, hide, unparent, and delete every widget in a layout (prevents ghost overlays!)."""
    while lay.count():
        ch = lay.takeAt(0)
        w = ch.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif ch.layout() is not None:
            clear_layout(ch.layout())


def format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} KB"
    if n < 1024**3:
        return f"{n / 1024**2:.1f} MB"
    return f"{n / 1024**3:.2f} GB"


def format_countdown(airing_ts: int) -> str:
    diff = max(0, int(airing_ts - time.time()))
    d, rem = divmod(diff, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d > 0:
        return f"in {d}d {h}h"
    if h > 0:
        return f"in {h}h {m}m"
    return f"in {m}m"


def parse_episode_range(spec: str, available: list[str]) -> list[str]:
    avail_set = set(available)
    chosen: list[str] = []
    for part in re.split(r"[,\s]+", spec.strip()):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            if a in available and b in available:
                ia, ib = available.index(a), available.index(b)
                chosen.extend(available[ia : ib + 1] if ia <= ib else available[ib : ia + 1])
        elif part in avail_set:
            chosen.append(part)
    out: list[str] = []
    seen: set[str] = set()
    for e in chosen:
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


# ---------------------------------------------------------------------------
# Full-Window Twilight Japanese Scene + 5-Petal Notched Sakura Animation
# ---------------------------------------------------------------------------

class JapaneseBackdrop(QWidget):
    """Paints a serene Japanese twilight landscape + continuous 5-petal sakura blossoms across the ENTIRE window."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.animate_fx = True
        self._tick_t = 0.0
        self._petals = [self._spawn_petal(init=True) for _ in range(42)]
        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 FPS smooth animation
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _spawn_petal(self, init: bool = False) -> dict:
        w = max(1280, self.width())
        h = max(720, self.height())
        depth = random.uniform(0.45, 1.25)
        return {
            "x": random.uniform(-40, w + 80),
            "y": random.uniform(-60, h + 20) if init else random.uniform(-45, -10),
            "size": 5.5 * depth + random.uniform(1.0, 4.0),
            "vy": (0.8 + random.uniform(0.2, 0.9)) * depth,
            "vx": (-0.65 - random.uniform(0.1, 0.45)) * depth,
            "phase": random.uniform(0, 6.283),
            "spin": random.uniform(-0.04, 0.04),
            "rot": random.uniform(0, 360),
            "alpha": int(95 + 115 * (depth - 0.35)),
            "color": random.choice(["#FF8CB4", "#FFA6C4", "#FF6FA0", "#FFC2D6", "#FFB3CC"]),
        }

    def set_animated(self, on: bool) -> None:
        self.animate_fx = on
        self.update()

    def _tick(self) -> None:
        if not self.animate_fx or not self.isVisible():
            return
        self._tick_t += 0.035
        w = max(400, self.width())
        h = max(300, self.height())
        for pt in self._petals:
            pt["phase"] += 0.04
            pt["y"] += pt["vy"]
            pt["x"] += pt["vx"] + math.sin(pt["phase"]) * 0.65
            pt["rot"] += math.degrees(pt["spin"]) + math.cos(pt["phase"]) * 0.6
            if pt["y"] > h + 30 or pt["x"] < -40:
                pt.update(self._spawn_petal(init=False))
                if pt["x"] < -40 or random.random() < 0.35:
                    pt["x"] = random.uniform(w * 0.25, w + 60)
                    pt["y"] = random.uniform(-35, h * 0.35)
        self.update()

    @staticmethod
    def _petal_path(size: float) -> QPainterPath:
        """Detailed notched cherry-blossom petal shape (not a plain oval!)."""
        s = size
        path = QPainterPath()
        path.moveTo(0, s * 0.95)
        path.cubicTo(-s * 0.95, s * 0.35, -s * 0.95, -s * 0.72, -s * 0.18, -s * 0.95)
        # Signature sakura tip notch
        path.lineTo(0, -s * 0.58)
        path.lineTo(s * 0.18, -s * 0.95)
        path.cubicTo(s * 0.95, -s * 0.72, s * 0.95, s * 0.35, 0, s * 0.95)
        path.closeSubpath()
        return path

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # 1. Twilight Indigo -> Plum -> Sakura-Dusk Sky Gradient
        sky = QLinearGradient(0, 0, w * 0.35, h)
        sky.setColorAt(0.0, QColor("#0B0A18"))
        sky.setColorAt(0.45, QColor("#151029"))
        sky.setColorAt(0.78, QColor("#291633"))
        sky.setColorAt(1.0, QColor("#3A1A36"))
        p.fillRect(0, 0, w, h, sky)

        # 2. Soft Twilight Moon + gentle atmospheric halo
        mx, my = w * 0.80, h * 0.22
        mr = min(w, h) * 0.085
        halo = QRadialGradient(mx, my, mr * 3.4)
        halo.setColorAt(0.0, QColor(255, 194, 214, 48))
        halo.setColorAt(0.45, QColor(255, 120, 165, 18))
        halo.setColorAt(1.0, QColor(255, 120, 165, 0))
        p.fillRect(0, 0, w, h, halo)
        moon = QRadialGradient(mx - mr * 0.2, my - mr * 0.2, mr * 1.1)
        moon.setColorAt(0.0, QColor(255, 240, 246, 175))
        moon.setColorAt(0.75, QColor(255, 196, 216, 145))
        moon.setColorAt(1.0, QColor(240, 130, 168, 95))
        p.setPen(Qt.NoPen)
        p.setBrush(moon)
        p.drawEllipse(QPointF(mx, my), mr, mr)

        # 3. Subtle distant stars
        rng = random.Random(42)
        for _ in range(38):
            sx = rng.uniform(0, w)
            sy = rng.uniform(0, h * 0.52)
            sr = rng.uniform(0.7, 1.8)
            sa = int(50 + 60 * abs(math.sin(self._tick_t * 0.8 + sx * 0.01)))
            p.setBrush(QColor(255, 232, 240, sa))
            p.drawEllipse(QPointF(sx, sy), sr, sr)

        # 4. Distant Mount Fuji snow-capped silhouette
        fx = w * 0.62
        fy_base = h * 0.90
        fh = min(h * 0.42, 340)
        fw = fh * 2.15
        fuji = QPainterPath()
        fuji.moveTo(fx - fw * 0.55, fy_base)
        fuji.quadTo(fx - fw * 0.20, fy_base - fh * 0.38, fx - fw * 0.08, fy_base - fh)
        fuji.lineTo(fx + fw * 0.08, fy_base - fh)
        fuji.quadTo(fx + fw * 0.20, fy_base - fh * 0.38, fx + fw * 0.55, fy_base)
        fuji.closeSubpath()
        fg = QLinearGradient(fx, fy_base - fh, fx, fy_base)
        fg.setColorAt(0.0, QColor(90, 58, 108, 130))
        fg.setColorAt(1.0, QColor(20, 14, 34, 210))
        p.setBrush(fg)
        p.drawPath(fuji)
        # Soft snowcap
        snow = QPainterPath()
        snow.moveTo(fx - fw * 0.08, fy_base - fh)
        snow.lineTo(fx + fw * 0.08, fy_base - fh)
        snow.lineTo(fx + fw * 0.16, fy_base - fh * 0.72)
        snow.lineTo(fx + fw * 0.07, fy_base - fh * 0.79)
        snow.lineTo(fx, fy_base - fh * 0.71)
        snow.lineTo(fx - fw * 0.08, fy_base - fh * 0.79)
        snow.lineTo(fx - fw * 0.16, fy_base - fh * 0.72)
        snow.closeSubpath()
        p.setBrush(QColor(255, 224, 236, 75))
        p.drawPath(snow)

        # 5. Soft rolling mist hills across the bottom
        hill1 = QPainterPath()
        hill1.moveTo(0, h)
        hill1.lineTo(0, h * 0.80)
        hill1.cubicTo(w * 0.28, h * 0.72, w * 0.55, h * 0.90, w, h * 0.76)
        hill1.lineTo(w, h)
        hill1.closeSubpath()
        p.setBrush(QColor(18, 12, 30, 195))
        p.drawPath(hill1)

        # 6. Subtle Traditional Vermilion Torii Gate silhouette (bottom-right)
        tx = w * 0.87
        ty = h * 0.86
        ts = min(w, h) * 0.00145
        p.setBrush(QColor(205, 58, 72, 68))
        # Pillars
        p.drawRect(QRectF(tx - 46 * ts * 1.1, ty - 115 * ts, 12 * ts, 155 * ts))
        p.drawRect(QRectF(tx + 34 * ts * 1.1, ty - 115 * ts, 12 * ts, 155 * ts))
        # Lower tie beam (nuki)
        p.drawRoundedRect(QRectF(tx - 70 * ts, ty - 84 * ts, 140 * ts, 11 * ts), 3, 3)
        # Upper curved lintel (kasagi)
        kasagi = QPainterPath()
        kasagi.moveTo(tx - 88 * ts, ty - 122 * ts)
        kasagi.quadTo(tx, ty - 108 * ts, tx + 88 * ts, ty - 122 * ts)
        kasagi.lineTo(tx + 82 * ts, ty - 106 * ts)
        kasagi.quadTo(tx, ty - 97 * ts, tx - 82 * ts, ty - 106 * ts)
        kasagi.closeSubpath()
        p.drawPath(kasagi)

        # 7. Distant 5-tier Pagoda silhouette (bottom-left)
        px = w * 0.14
        py_base = h * 0.88
        ps = min(w, h) * 0.00115
        p.setBrush(QColor(28, 18, 42, 190))
        for tier in range(5):
            tw = (88 - tier * 12) * ps
            ty_t = py_base - tier * 32 * ps
            p.drawRect(QRectF(px - tw * 0.34, ty_t - 26 * ps, tw * 0.68, 26 * ps))
            roof = QPainterPath()
            roof.moveTo(px - tw * 0.68, ty_t - 24 * ps)
            roof.lineTo(px + tw * 0.68, ty_t - 24 * ps)
            roof.lineTo(px + tw * 0.44, ty_t - 35 * ps)
            roof.lineTo(px - tw * 0.44, ty_t - 35 * ps)
            roof.closeSubpath()
            p.drawPath(roof)
        p.drawRect(QRectF(px - 2.5 * ps, py_base - 210 * ps, 5 * ps, 52 * ps))

        # 8. Subtle sakura branch sweeping in from top-right corner
        p.setPen(QPen(QColor(48, 24, 38, 185), 5, Qt.SolidLine, Qt.RoundCap))
        br = QPainterPath()
        br.moveTo(w + 10, h * 0.05)
        br.quadTo(w * 0.86, h * 0.10, w * 0.72, h * 0.03)
        p.drawPath(br)
        p.setPen(Qt.NoPen)
        for bx, by, bs in [(w * 0.94, h * 0.06, 9), (w * 0.88, h * 0.09, 11), (w * 0.81, h * 0.07, 9.5), (w * 0.76, h * 0.05, 8.5)]:
            for ang in range(0, 360, 72):
                p.save()
                p.translate(bx, by)
                p.rotate(ang + 15)
                p.setBrush(QColor(255, 166, 196, 175))
                p.drawPath(self._petal_path(bs))
                p.restore()
            p.setBrush(QColor("#FFF0F5"))
            p.drawEllipse(QPointF(bx, by), 2.2, 2.2)

        # 9. Soft pulsing corner paper-lantern glow
        pulse = 0.88 + 0.12 * math.sin(self._tick_t * 1.4)
        for lx, ly in [(w * 0.05, h * 0.10), (w * 0.96, h * 0.14)]:
            lg = QRadialGradient(lx, ly, 120 * pulse)
            lg.setColorAt(0.0, QColor(255, 140, 82, int(48 * pulse)))
            lg.setColorAt(1.0, QColor(255, 140, 82, 0))
            p.fillRect(QRectF(lx - 130, ly - 130, 260, 260), lg)

        # 10. Detailed drifting 5-petal-notched cherry blossom petals across ENTIRE screen!
        if self.animate_fx:
            for pt in self._petals:
                p.save()
                p.translate(pt["x"], pt["y"])
                p.rotate(pt["rot"])
                c = QColor(pt["color"])
                c.setAlpha(pt["alpha"])
                grad = QRadialGradient(0, -pt["size"] * 0.3, pt["size"] * 1.1)
                grad.setColorAt(0.0, QColor(255, 232, 240, pt["alpha"]))
                grad.setColorAt(1.0, c)
                p.setBrush(grad)
                p.drawPath(self._petal_path(pt["size"]))
                p.restore()

        p.end()


# ---------------------------------------------------------------------------
# Cinematic Full-Bleed Banner Widget (SCOPED stylesheet — NEVER breaks buttons!)
# ---------------------------------------------------------------------------

class BannerBackdrop(QFrame):
    def __init__(self, radius: int = 16, min_h: int = 248):
        super().__init__()
        self.setObjectName("bannerBackdrop")
        self._radius = radius
        self._bg_pm: Optional[QPixmap] = None
        self._accent = QColor(ORANGE)
        self.setMinimumHeight(min_h)
        # SCOPED to QFrame#bannerBackdrop so child QPushButtons keep their own styles!
        self.setStyleSheet("QFrame#bannerBackdrop { background: transparent; border: none; }")

    def set_banner(self, raw: Optional[bytes], accent_hex: str = ORANGE) -> None:
        self._accent = QColor(accent_hex) if QColor(accent_hex).isValid() else QColor(ORANGE)
        self._bg_pm = decode_pixmap(raw) if raw else None
        self.update()

    def clear_banner(self, accent_hex: str = ORANGE) -> None:
        self._accent = QColor(accent_hex) if QColor(accent_hex).isValid() else QColor(ORANGE)
        self._bg_pm = None
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        path = QPainterPath()
        path.addRoundedRect(0, 0, rect.width(), rect.height(), self._radius, self._radius)
        p.setClipPath(path)

        base = QLinearGradient(0, 0, rect.width(), rect.height())
        c1 = QColor(self._accent)
        c1.setAlpha(75)
        base.setColorAt(0.0, QColor("#161124"))
        base.setColorAt(1.0, c1)
        p.fillRect(rect, base)

        if self._bg_pm and not self._bg_pm.isNull():
            scaled = self._bg_pm.scaled(rect.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            sx = max(0, (scaled.width() - rect.width()) // 2)
            sy = max(0, (scaled.height() - rect.height()) // 2)
            p.setOpacity(0.58)
            p.drawPixmap(0, 0, scaled, sx, sy, rect.width(), rect.height())
            p.setOpacity(1.0)

        scrim_h = QLinearGradient(0, 0, rect.width(), 0)
        scrim_h.setColorAt(0.0, QColor(11, 9, 20, 248))
        scrim_h.setColorAt(0.55, QColor(11, 9, 20, 198))
        scrim_h.setColorAt(1.0, QColor(11, 9, 20, 95))
        p.fillRect(rect, scrim_h)

        scrim_v = QLinearGradient(0, rect.height() * 0.5, 0, rect.height())
        scrim_v.setColorAt(0.0, QColor(9, 8, 18, 0))
        scrim_v.setColorAt(1.0, QColor(9, 8, 18, 222))
        p.fillRect(rect, scrim_v)

        pen = QPen(QColor(255, 194, 212, 65))
        pen.setWidth(1)
        p.setPen(pen)
        p.drawPath(path)
        p.end()


# ---------------------------------------------------------------------------
# Rebuilt Top-10 Ranked Card (NO clipped numerals, NO cut-off titles!)
# ---------------------------------------------------------------------------

class RankedCard(QFrame):
    clicked = Signal(object)

    def __init__(self, rank: int, anime: AnimeInfo, pool: QThreadPool, settings: dict):
        super().__init__()
        self.anime = anime
        self.setObjectName("rankedCard")
        self.setFixedSize(222, 246)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("QFrame#rankedCard { background: transparent; border: none; }")

        # Rank numeral in crisp left gutter (fully visible, never clipped!)
        self.rank_lbl = QLabel(f"{rank:02d}", self)
        self.rank_lbl.setGeometry(0, 108, 72, 74)
        self.rank_lbl.setAlignment(Qt.AlignRight | Qt.AlignBottom)
        self.rank_lbl.setStyleSheet(
            f'background: transparent; color: {ORANGE if rank <= 3 else SAKURA}; '
            f'font-family: "{FONT_DISPLAY}", "{FONT_BODY}", sans-serif; '
            f'font-size: 46px; font-weight: 900; letter-spacing: -2px;'
        )

        # Poster cleanly beside the rank numeral
        self.img = QLabel(self)
        self.img.setGeometry(78, 6, 134, 182)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet(f"background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 10px;")
        self.img.setPixmap(svg_pixmap("image", MUTED, 24))

        # Score pill overlay
        if anime.score:
            sp = QLabel(f"{anime.score}%", self.img)
            sp.setStyleSheet(
                f"background: rgba(11,9,20,220); color: {ORANGE_LIGHT}; border: 1px solid rgba(244,117,33,130);"
                "border-radius: 5px; padding: 1px 5px; font-size: 9.5px; font-weight: 800;"
            )
            sp.adjustSize()
            sp.move(134 - sp.width() - 6, 6)

        # Clean 2-line elided title below poster (zero clipping!)
        tfont = QFont(FONT_BODY)
        tfont.setPixelSize(11)
        tfont.setBold(True)
        tl = QLabel(elide_two_lines(anime.title, tfont, 134), self)
        tl.setFont(tfont)
        tl.setGeometry(78, 194, 134, 42)
        tl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        tl.setStyleSheet("background: transparent; color: #F2EFF9;")

        if anime.cover_url or anime.banner_url:
            w = Worker(fetch_image_bytes, anime.cover_url or anime.banner_url, settings.get("proxy_url", ""), bool(settings.get("verify_ssl", True)))
            w.signals.result.connect(lambda d: self.img.setPixmap(rounded_cover_pixmap(d, 134, 182, 9, bottom_scrim=True)) if d else None)
            pool.start(w)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.anime)
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Stylized Streaming Poster Card (zero clipped titles, franchise season badge)
# ---------------------------------------------------------------------------

DENSITY_SPECS = {
    "compact": (168, 232, 184),
    "normal": (196, 268, 212),
    "large": (228, 312, 244),
}


class AnimeCard(QFrame):
    clicked = Signal(object)

    def __init__(
        self,
        anime: AnimeInfo,
        pool: QThreadPool,
        settings: dict,
        subtitle_override: str = "",
        watched_count: int = 0,
        pinned: bool = False,
    ):
        super().__init__()
        self.anime = anime
        accent = anime.cover_color if QColor(anime.cover_color).isValid() else ORANGE
        self._accent = accent
        density = settings.get("grid_density", "normal")
        cw, ch, _ = DENSITY_SPECS.get(density, DENSITY_SPECS["normal"])
        self._iw = cw - 12
        self._ih = ch - 52
        self.setObjectName("animeCard")
        self.setFixedSize(cw, ch + 58)
        self.setCursor(Qt.PointingHandCursor)
        self._apply_style(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 9)
        lay.setSpacing(5)

        self.img = QLabel()
        self.img.setFixedSize(self._iw, self._ih)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet(f"background: {GLASS_PANEL}; border-radius: 9px;")
        self.img.setPixmap(svg_pixmap("image", MUTED, 28))
        lay.addWidget(self.img)

        audio_txt = "SUB/DUB" if anime.dub_count > 0 else "SUB"
        tl_badge = QLabel(audio_txt, self.img)
        tl_badge.move(7, 7)
        tl_badge.setStyleSheet(
            "background: rgba(11,9,20,218); color: #F8F6FC; border: 1px solid rgba(255,255,255,35);"
            "border-radius: 5px; padding: 2px 6px; font-size: 9.5px; font-weight: 800;"
        )
        tl_badge.adjustSize()

        if anime.score:
            tr_badge = QLabel(f"{anime.score}%", self.img)
            tr_badge.setStyleSheet(
                f"background: rgba(11,9,20,220); color: {ORANGE_LIGHT}; border: 1px solid rgba(244,117,33,130);"
                "border-radius: 5px; padding: 2px 6px; font-size: 9.5px; font-weight: 800;"
            )
            tr_badge.adjustSize()
            tr_badge.move(self._iw - tr_badge.width() - 7, 7)

        # Franchise season count badge (bottom-right of poster)
        if len(anime.seasons) > 1:
            sb = QLabel(f"{len(anime.seasons)} Seasons/Extras", self.img)
            sb.setStyleSheet(
                f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CRIMSON}, stop:1 {ORANGE});"
                "color: #FFFFFF; border-radius: 5px; padding: 2px 6px; font-size: 9.5px; font-weight: 800;"
            )
            sb.adjustSize()
            sb.move(self._iw - sb.width() - 7, self._ih - sb.height() - 7)

        if pinned:
            pin_lbl = QLabel(self.img)
            pin_lbl.setPixmap(svg_pixmap("pin", ORANGE, 14))
            pin_lbl.setStyleSheet("background: rgba(11,9,20,215); border-radius: 10px; padding: 3px;")
            pin_lbl.adjustSize()
            pin_lbl.move(7, self._ih - pin_lbl.height() - 7)

        if watched_count > 0 and anime.ep_count > 0:
            pbar = QProgressBar()
            pbar.setProperty("class", "miniBar")
            pbar.setTextVisible(False)
            pbar.setFixedHeight(4)
            pbar.setRange(0, anime.ep_count)
            pbar.setValue(min(watched_count, anime.ep_count))
            lay.addWidget(pbar)

        tfont = QFont(FONT_BODY)
        tfont.setPixelSize(12)
        tfont.setBold(True)
        title_lbl = QLabel(elide_two_lines(anime.title, tfont, self._iw - 4))
        title_lbl.setFont(tfont)
        title_lbl.setFixedHeight(36)
        title_lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        title_lbl.setStyleSheet("background: transparent; color: #F8F6FC;")
        lay.addWidget(title_lbl)

        parts = [subtitle_override] if subtitle_override else [
            x for x in [
                str(anime.season_year) if anime.season_year else "",
                anime.format,
                f"{anime.ep_count} Eps" if anime.ep_count else "",
            ] if x
        ]
        meta = QLabel("  ·  ".join(parts) or "Anime")
        meta.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT if subtitle_override else MUTED}; font-size: 10.5px; font-weight: 600;")
        lay.addWidget(meta)

        if anime.cover_url or anime.banner_url:
            w = Worker(fetch_image_bytes, anime.cover_url or anime.banner_url, settings.get("proxy_url", ""), bool(settings.get("verify_ssl", True)))
            w.signals.result.connect(self._on_image)
            pool.start(w)

    def _apply_style(self, hovered: bool) -> None:
        if hovered:
            self.setStyleSheet(f"QFrame#animeCard {{ background: {GLASS_CARD_HOVER}; border: 1.5px solid {self._accent}; border-radius: 12px; }}")
        else:
            self.setStyleSheet(f"QFrame#animeCard {{ background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}")

    def enterEvent(self, event) -> None:
        self._apply_style(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._apply_style(False)
        super().leaveEvent(event)

    def _on_image(self, data: Optional[bytes]) -> None:
        if not data:
            return
        pm = rounded_cover_pixmap(data, self._iw, self._ih, 9, bottom_scrim=True)
        if not pm.isNull():
            self.img.setPixmap(pm)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.anime)
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Airing This Week Card (compact live release schedule card)
# ---------------------------------------------------------------------------

class AiringCard(QFrame):
    clicked = Signal(object)

    def __init__(self, entry: AiringEntry, pool: QThreadPool, settings: dict):
        super().__init__()
        self.entry = entry
        self.setObjectName("animeCard")
        self.setFixedSize(284, 88)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(f"QFrame#animeCard {{ background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 11px; }}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 8, 10, 8)
        lay.setSpacing(10)

        self.img = QLabel()
        self.img.setFixedSize(50, 70)
        self.img.setAlignment(Qt.AlignCenter)
        self.img.setStyleSheet(f"background: {GLASS_PANEL}; border-radius: 7px;")
        self.img.setPixmap(svg_pixmap("image", MUTED, 18))
        lay.addWidget(self.img)

        col = QVBoxLayout()
        col.setSpacing(3)
        tfont = QFont(FONT_BODY)
        tfont.setPixelSize(11)
        tfont.setBold(True)
        tl = QLabel(elide_two_lines(entry.anime.title, tfont, 198))
        tl.setFont(tfont)
        tl.setStyleSheet("background: transparent; color: #F8F6FC;")
        col.addWidget(tl)

        cd = QLabel(f"Ep {entry.episode}  ·  {format_countdown(entry.airing_at)}")
        cd.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-size: 11px; font-weight: 700;")
        col.addWidget(cd)
        col.addStretch(1)
        lay.addLayout(col, 1)

        if entry.anime.cover_url:
            w = Worker(fetch_image_bytes, entry.anime.cover_url, settings.get("proxy_url", ""), bool(settings.get("verify_ssl", True)))
            w.signals.result.connect(lambda d: self.img.setPixmap(rounded_cover_pixmap(d, 50, 70, 7)) if d else None)
            pool.start(w)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.entry.anime)
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Rich Crunchyroll-Style Episode Row (Thumbnail + Ep # + Name + Desc!)
# ---------------------------------------------------------------------------

class EpisodeRow(QFrame):
    play_clicked = Signal(str)
    dl_clicked = Signal(str)
    watch_toggled = Signal(str)

    def __init__(self, ep: EpisodeInfo, watched: bool, pool: QThreadPool, settings: dict):
        super().__init__()
        self.ep = ep
        self.setObjectName("epRowWatched" if watched else "epRow")
        self.setFixedHeight(86)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 12, 8)
        lay.setSpacing(14)

        # 16:9 thumbnail
        self.thumb = QLabel()
        self.thumb.setFixedSize(124, 70)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setStyleSheet(f"background: rgba(14,11,24,230); border-radius: 8px;")
        self.thumb.setPixmap(svg_pixmap("play", ORANGE if not watched else GREEN, 22))
        self.thumb.setCursor(Qt.PointingHandCursor)
        lay.addWidget(self.thumb)

        if ep.image_url:
            w = Worker(fetch_image_bytes, ep.image_url, settings.get("proxy_url", ""), bool(settings.get("verify_ssl", True)))
            w.signals.result.connect(lambda d: self.thumb.setPixmap(rounded_cover_pixmap(d, 124, 70, 8)) if d else None)
            pool.start(w)

        # Title + meta + snippet
        col = QVBoxLayout()
        col.setSpacing(2)
        full_title = f"Ep {ep.number}  ·  {ep.title}" if ep.title else f"Episode {ep.number}"
        fm = QFontMetrics(QFont(FONT_DISPLAY, 11, QFont.Bold))
        tl = QLabel(fm.elidedText(full_title, Qt.ElideRight, 620))
        tl.setStyleSheet(f'background: transparent; font-family: "{FONT_DISPLAY}", "{FONT_BODY}"; font-size: 13.5px; font-weight: 700; color: {TEXT};')
        col.addWidget(tl)

        meta_bits = [x for x in [f"{ep.duration_min}m" if ep.duration_min else "", ep.air_date, "Watched" if watched else ""] if x]
        if meta_bits:
            ml = QLabel("  ·  ".join(meta_bits))
            ml.setStyleSheet(f"background: transparent; color: {GREEN if watched else SAKURA}; font-size: 10.5px; font-weight: 600;")
            col.addWidget(ml)

        if ep.description:
            dfm = QFontMetrics(QFont(FONT_BODY, 9))
            dl = QLabel(dfm.elidedText(ep.description.replace("\n", " "), Qt.ElideRight, 700))
            dl.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11px;")
            col.addWidget(dl)
        col.addStretch(1)
        lay.addLayout(col, 1)

        # Action buttons
        play_b = QPushButton(" Play")
        play_b.setObjectName("primaryBtn" if not watched else "secondaryBtn")
        play_b.setIcon(svg_icon("play", "#120B08" if not watched else GREEN, 13))
        play_b.setMinimumWidth(94)
        play_b.clicked.connect(lambda: self.play_clicked.emit(ep.number))
        lay.addWidget(play_b)

        chk_b = QPushButton()
        chk_b.setObjectName("secondaryBtn")
        chk_b.setIcon(svg_icon("check", GREEN if watched else MUTED, 14))
        chk_b.setToolTip("Toggle Watched")
        chk_b.setFixedSize(36, 36)
        chk_b.clicked.connect(lambda: self.watch_toggled.emit(ep.number))
        lay.addWidget(chk_b)

        dl_b = QPushButton()
        dl_b.setObjectName("secondaryBtn")
        dl_b.setIcon(svg_icon("download", ORANGE, 14))
        dl_b.setToolTip(f"Download Episode {ep.number}")
        dl_b.setFixedSize(36, 36)
        dl_b.clicked.connect(lambda: self.dl_clicked.emit(ep.number))
        lay.addWidget(dl_b)


# ---------------------------------------------------------------------------
# Download Widgets (Active + Grouped by Anime with Auto-Delete)
# ---------------------------------------------------------------------------

class ActiveDownloadRow(QFrame):
    retry_clicked = Signal(object)

    def __init__(self, title: str, episode: str, mode: str, cancel_ev: threading.Event, pause_ev: threading.Event, payload: dict):
        super().__init__()
        self.setObjectName("activeDlRow")
        self.setStyleSheet(f"QFrame#activeDlRow {{ background: {GLASS_CARD}; border: 1px solid {BORDER}; border-radius: 9px; }}")
        self.cancel_ev = cancel_ev
        self.pause_ev = pause_ev
        self.payload = payload

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(5)
        top = QHBoxLayout()
        self.lbl = QLabel(f"{title} — Ep {episode} [{mode.upper()}]")
        self.lbl.setStyleSheet("background: transparent; font-weight: 700; font-size: 12.2px;")
        top.addWidget(self.lbl, 1)
        self.status_lbl = QLabel("Probing providers...")
        self.status_lbl.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11px;")
        top.addWidget(self.status_lbl)
        self.pause_btn = QPushButton()
        self.pause_btn.setObjectName("secondaryBtn")
        self.pause_btn.setIcon(svg_icon("pause", TEXT, 12))
        self.pause_btn.setFixedSize(30, 28)
        self.pause_btn.clicked.connect(self._toggle_pause)
        top.addWidget(self.pause_btn)
        self.act_btn = QPushButton()
        self.act_btn.setObjectName("secondaryBtn")
        self.act_btn.setIcon(svg_icon("x", TEXT, 12))
        self.act_btn.setFixedSize(30, 28)
        self.act_btn.setToolTip("Cancel")
        self.act_btn.clicked.connect(self._on_act)
        top.addWidget(self.act_btn)
        lay.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setProperty("class", "dlBar")
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        lay.addWidget(self.bar)

    def _toggle_pause(self) -> None:
        if self.pause_ev.is_set():
            self.pause_ev.clear()
            self.pause_btn.setIcon(svg_icon("pause", TEXT, 12))
            self.status_lbl.setText("Resumed...")
        else:
            self.pause_ev.set()
            self.pause_btn.setIcon(svg_icon("play", ORANGE, 12))
            self.status_lbl.setText("Paused")

    def _on_act(self) -> None:
        if self.act_btn.toolTip() == "Retry":
            self.retry_clicked.emit(self.payload)
        else:
            self.cancel_ev.set()
            self.status_lbl.setText("Cancelling...")
            self.act_btn.setEnabled(False)
            self.pause_btn.setEnabled(False)

    def set_progress(self, frac: float, txt: str) -> None:
        self.bar.setValue(int(max(0.0, min(1.0, frac)) * 100))
        self.status_lbl.setText(txt)

    def set_failed(self, err: str) -> None:
        self.lbl.setStyleSheet(f"background: transparent; color: {RED}; font-weight: 700; font-size: 12.2px;")
        self.status_lbl.setText(err[:68])
        self.pause_btn.hide()
        self.act_btn.setIcon(svg_icon("refresh", ORANGE, 12))
        self.act_btn.setToolTip("Retry")
        self.act_btn.setEnabled(True)


class SeriesDownloadCard(QFrame):
    play_file = Signal(str)
    retention_changed = Signal(str, int)
    delete_series = Signal(str)

    def __init__(self, title: str, entries: list[dict], cover_url: str, retention_days: int, pool: QThreadPool, settings: dict):
        super().__init__()
        self.setObjectName("seriesCard")
        self.title = title
        self._expanded = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(14)
        thumb = QLabel()
        thumb.setFixedSize(56, 80)
        thumb.setAlignment(Qt.AlignCenter)
        thumb.setStyleSheet(f"background: {GLASS_CARD}; border-radius: 7px;")
        thumb.setPixmap(svg_pixmap("image", MUTED, 20))
        hdr.addWidget(thumb)
        if cover_url:
            w = Worker(fetch_image_bytes, cover_url, settings.get("proxy_url", ""), bool(settings.get("verify_ssl", True)))
            w.signals.result.connect(lambda d: thumb.setPixmap(rounded_cover_pixmap(d, 56, 80, 7)) if d else None)
            pool.start(w)

        info = QVBoxLayout()
        info.setSpacing(4)
        tl = QLabel(title)
        tl.setStyleSheet(f'background: transparent; font-family: "{FONT_DISPLAY}"; font-size: 15.5px; font-weight: 800;')
        info.addWidget(tl)
        total_bytes = sum(Path(e["path"]).stat().st_size for e in entries if e.get("path") and Path(e["path"]).exists())
        ml = QLabel(f"{len(entries)} episode(s) saved  ·  {format_bytes(total_bytes)}")
        ml.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 12px;")
        info.addWidget(ml)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        rl = QLabel("Auto-delete:")
        rl.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11.5px;")
        ctrl.addWidget(rl)
        self.ret_box = QComboBox()
        for label, days in RETENTION_OPTIONS:
            self.ret_box.addItem(label, days)
        self.ret_box.setCurrentIndex(max(0, self.ret_box.findData(retention_days)))
        self.ret_box.currentIndexChanged.connect(lambda: self.retention_changed.emit(self.title, int(self.ret_box.currentData())))
        ctrl.addWidget(self.ret_box)
        if entries and entries[0].get("path") and Path(entries[0]["path"]).exists():
            folder = str(Path(entries[0]["path"]).parent)
            fb = QPushButton(" Folder")
            fb.setObjectName("secondaryBtn")
            fb.setIcon(svg_icon("folder", TEXT, 13))
            fb.clicked.connect(lambda: _open_folder(folder))
            ctrl.addWidget(fb)
        db = QPushButton(" Delete")
        db.setObjectName("dangerBtn")
        db.setIcon(svg_icon("trash", "#FF99AA", 13))
        db.clicked.connect(lambda: self.delete_series.emit(self.title))
        ctrl.addWidget(db)
        ctrl.addStretch(1)
        info.addLayout(ctrl)
        hdr.addLayout(info, 1)

        self.toggle_btn = QPushButton(" Episodes")
        self.toggle_btn.setObjectName("secondaryBtn")
        self.toggle_btn.setIcon(svg_icon("chevron_right", ORANGE, 14))
        self.toggle_btn.clicked.connect(self._toggle)
        hdr.addWidget(self.toggle_btn)
        outer.addLayout(hdr)

        self.ep_container = QWidget()
        self.ep_container.setStyleSheet("background: transparent;")
        el = QVBoxLayout(self.ep_container)
        el.setContentsMargins(68, 4, 0, 0)
        el.setSpacing(6)
        for e in sorted(entries, key=lambda x: float(x["episode"]) if re.match(r"^\d+(\.\d+)?$", str(x["episode"])) else 0):
            if not (e.get("path") and Path(e["path"]).exists()):
                continue
            row = QHBoxLayout()
            sz = format_bytes(Path(e["path"]).stat().st_size)
            age_d = max(0, int((time.time() - float(e.get("created_at", time.time()))) / 86400))
            age_s = "today" if age_d == 0 else f"{age_d}d ago"
            lbl = QLabel(f"Episode {e['episode']}  ·  {e.get('mode','sub').upper()}  ·  {sz}  ·  {age_s}")
            lbl.setStyleSheet(f"background: transparent; color: {TEXT}; font-size: 12px;")
            row.addWidget(lbl, 1)
            pb = QPushButton(" Play")
            pb.setObjectName("secondaryBtn")
            pb.setIcon(svg_icon("play", ORANGE, 12))
            pb.clicked.connect(lambda _=False, fp=e["path"]: self.play_file.emit(fp))
            row.addWidget(pb)
            rv = QPushButton()
            rv.setObjectName("secondaryBtn")
            rv.setIcon(svg_icon("folder", TEXT, 12))
            rv.setFixedWidth(32)
            rv.clicked.connect(lambda _=False, fp=e["path"]: _reveal_file(fp))
            row.addWidget(rv)
            el.addLayout(row)
        self.ep_container.hide()
        outer.addWidget(self.ep_container)

    def _toggle(self) -> None:
        self._expanded = not self._expanded
        self.ep_container.setVisible(self._expanded)
        self.toggle_btn.setIcon(svg_icon("chevron_down" if self._expanded else "chevron_right", ORANGE, 14))


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

class KitsuneTubeWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.store = LibraryStore()
        self.client = MiruroClient(self.store.settings)
        self.pool = QThreadPool.globalInstance()
        self.pool.setMaxThreadCount(16)

        self.setWindowTitle("KitsuneTube — Twilight Anime Hub")
        self.setWindowIcon(load_app_icon_pixmap(64))
        self.resize(int(self.store.settings.get("win_w", 1360)), int(self.store.settings.get("win_h", 860)))
        self.setMinimumSize(1000, 660)

        self.current_anime: Optional[AnimeInfo] = None
        self.current_seasons: list[AnimeInfo] = []
        self.current_episodes: list[EpisodeInfo] = []
        self.current_ep_chunk: int = 0
        self.last_stream_url: str = ""
        self.discover_items: list[AnimeInfo] = []
        self.discover_page: int = 1
        self.active_genre: str = ""
        self.hero_items: list[AnimeInfo] = []
        self.hero_idx: int = 0
        self.weekly_entries: list[AiringEntry] = []
        self.active_day: int = 0
        self.search_raw_items: list[AnimeInfo] = []
        self.search_items: list[AnimeInfo] = []
        self.loading_count: int = 0
        self.nav_buttons: dict[str, QPushButton] = {}
        self.nav_icons: dict[str, str] = {}
        self.genre_btns: dict[str, QPushButton] = {}
        self.day_btns: dict[int, QPushButton] = {}
        self._fade_anim: Optional[QPropertyAnimation] = None

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(lambda: self.toast.hide())

        self._hero_timer = QTimer(self)
        self._hero_timer.setInterval(8500)
        self._hero_timer.timeout.connect(lambda: self._step_hero(1))
        self._hero_timer.start()

        self._build_ui()
        self._bind_shortcuts()

        removed, freed = self.store.cleanup_expired_downloads()
        if removed:
            self.show_toast(f"Auto-cleaned {removed} expired episode(s) ({format_bytes(freed)} freed).")

        self.navigate("discover", animate=False)
        self._load_discover(reset=True)
        self._load_weekly()

    def _begin_load(self) -> None:
        self.loading_count += 1
        self.top_loader.setRange(0, 0)
        self.top_loader.show()

    def _end_load(self) -> None:
        self.loading_count = max(0, self.loading_count - 1)
        if self.loading_count == 0:
            self.top_loader.setRange(0, 100)
            self.top_loader.setValue(0)
            self.top_loader.hide()

    def show_toast(self, msg: str, is_error: bool = False, ms: int = 4800) -> None:
        bg = "rgba(85, 22, 36, 238)" if is_error else "rgba(44, 24, 18, 238)"
        fg = "#FFA3B1" if is_error else ORANGE_LIGHT
        bd = RED if is_error else ORANGE
        self.toast.setStyleSheet(f"background: {bg}; color: {fg}; border-bottom: 1px solid {bd}; padding: 5px 24px; font-weight: 600; font-size: 12px;")
        self.toast.setText(msg)
        self.toast.show()
        self._toast_timer.start(ms)

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+K"), self, activated=lambda: self.search_input.setFocus())
        QShortcut(QKeySequence("Ctrl+L"), self, activated=lambda: (self.search_input.setFocus(), self.search_input.selectAll()))
        QShortcut(QKeySequence("/"), self, activated=lambda: self.search_input.setFocus() if not self.search_input.hasFocus() else None)
        QShortcut(QKeySequence("Escape"), self, activated=lambda: self.navigate("discover") if self.stack.currentIndex() == 6 else None)
        QShortcut(QKeySequence("F5"), self, activated=lambda: self._load_discover(reset=True))
        QShortcut(QKeySequence("?"), self, activated=self._show_shortcuts)
        for idx, key in enumerate(("discover", "search", "history", "watchlist", "downloads", "settings"), start=1):
            QShortcut(QKeySequence(f"Ctrl+{idx}"), self, activated=lambda k=key: self.navigate(k))

    def _show_shortcuts(self) -> None:
        QMessageBox.information(
            self,
            "Keyboard Shortcuts",
            "Ctrl+K / /  — Focus Search\n"
            "Ctrl+L      — Select Search Bar\n"
            "Ctrl+1..6   — Switch Sidebar Tab\n"
            "Esc         — Back from Show Detail\n"
            "F5          — Refresh Discover\n"
            "?           — Show This Help",
        )

    def _build_ui(self) -> None:
        # Root widget is the full-window Japanese twilight + sakura backdrop!
        self.backdrop = JapaneseBackdrop()
        self.backdrop.set_animated(bool(self.store.settings.get("sakura_bg", True)))
        self.setCentralWidget(self.backdrop)

        main = QHBoxLayout(self.backdrop)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)

        # ---- Translucent Glass Sidebar ----
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(226)
        slay = QVBoxLayout(sidebar)
        slay.setContentsMargins(14, 20, 14, 14)
        slay.setSpacing(5)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        li = QLabel()
        li.setPixmap(load_app_icon_pixmap(40))
        li.setFixedSize(40, 40)
        li.setStyleSheet("background: transparent;")
        brand.addWidget(li)
        lt = QVBoxLayout()
        lt.setSpacing(0)
        logo = QLabel("KitsuneTube")
        logo.setObjectName("brandTitle")
        lt.addWidget(logo)
        sub = QLabel("狐チューブ · ANIME")
        sub.setObjectName("brandSub")
        lt.addWidget(sub)
        brand.addLayout(lt, 1)
        slay.addLayout(brand)
        slay.addSpacing(22)

        for key, label, jp, ico in [
            ("discover", "Discover", "発見", "flame"),
            ("search", "Search", "検索", "search"),
            ("manga", "Manga", "漫画", "book"),
            ("history", "Continue", "視聴", "clock"),
            ("watchlist", "Watchlist", "保存", "bookmark"),
            ("downloads", "Downloads", "取得", "download"),
            ("settings", "Settings", "設定", "settings"),
        ]:
            btn = QPushButton(f"  {label}   {jp}")
            btn.setProperty("class", "navBtn")
            btn.setIcon(svg_icon(ico, MUTED, 16))
            btn.setIconSize(QSize(16, 16))
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self.navigate(k))
            self.nav_buttons[key] = btn
            self.nav_icons[key] = ico
            slay.addWidget(btn)

        slay.addStretch(1)

        kb_btn = QPushButton("  Shortcuts (?)")
        kb_btn.setProperty("class", "navBtn")
        kb_btn.setIcon(svg_icon("keyboard", MUTED, 15))
        kb_btn.setCursor(Qt.PointingHandCursor)
        kb_btn.clicked.connect(self._show_shortcuts)
        slay.addWidget(kb_btn)

        player_ok = bool(self.store.settings.get("player_path") and Path(self.store.settings["player_path"]).exists())
        pname = Path(self.store.settings.get("player_path", "mpv")).stem if player_ok else "Missing"
        env_card = QFrame()
        env_card.setObjectName("panel")
        el = QVBoxLayout(env_card)
        el.setContentsMargins(11, 8, 11, 8)
        el.setSpacing(2)
        eh = QLabel(f"Player: {pname}")
        eh.setStyleSheet(f"background: transparent; color: {GREEN if player_ok else RED}; font-size: 11px; font-weight: 700;")
        el.addWidget(eh)
        ef = QLabel(f"Failover ON · {'OS CA' if TRUSTSTORE_ACTIVE else 'Std CA'}")
        ef.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 10px;")
        el.addWidget(ef)
        slay.addWidget(env_card)
        main.addWidget(sidebar)

        # ---- Right pane ----
        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(0)

        topbar = QFrame()
        topbar.setObjectName("topbar")
        topbar.setFixedHeight(64)
        tlay = QHBoxLayout(topbar)
        tlay.setContentsMargins(22, 0, 22, 0)
        tlay.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("searchInput")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Search anime (Ctrl+K) — Kaguya-sama, Naruto, Frieren...")
        self.search_input.returnPressed.connect(self._do_search)
        tlay.addWidget(self.search_input, 1)

        clr_btn = QPushButton()
        clr_btn.setObjectName("secondaryBtn")
        clr_btn.setIcon(svg_icon("x", MUTED, 14))
        clr_btn.setToolTip("Clear search & return to Discover")
        clr_btn.setFixedWidth(36)
        clr_btn.clicked.connect(self._reset_search)
        tlay.addWidget(clr_btn)

        sbtn = QPushButton(" Search")
        sbtn.setObjectName("primaryBtn")
        sbtn.setIcon(svg_icon("search", "#120B08", 15))
        sbtn.clicked.connect(self._do_search)
        tlay.addWidget(sbtn)

        rand_btn = QPushButton(" Surprise Me")
        rand_btn.setObjectName("secondaryBtn")
        rand_btn.setIcon(svg_icon("shuffle", SAKURA, 14))
        rand_btn.clicked.connect(self._surprise_me)
        tlay.addWidget(rand_btn)

        rbtn = QPushButton()
        rbtn.setObjectName("secondaryBtn")
        rbtn.setIcon(svg_icon("refresh", TEXT, 15))
        rbtn.setToolTip("Refresh Discover (F5)")
        rbtn.setFixedWidth(38)
        rbtn.clicked.connect(lambda: (self._load_discover(reset=True), self._load_weekly()))
        tlay.addWidget(rbtn)
        rlay.addWidget(topbar)

        self.top_loader = QProgressBar()
        self.top_loader.setObjectName("topLoader")
        self.top_loader.setTextVisible(False)
        self.top_loader.setFixedHeight(3)
        self.top_loader.hide()
        rlay.addWidget(self.top_loader)

        self.toast = QLabel("")
        self.toast.setFixedHeight(30)
        self.toast.hide()
        rlay.addWidget(self.toast)

        self.stack = QStackedWidget()
        rlay.addWidget(self.stack, 1)

        self.page_discover = self._make_discover_page()
        self.page_search = self._make_search_page()
        self.page_history = self._make_simple_grid_page("Continue Watching", "続視聴")
        self.page_watchlist = self._make_watchlist_page()
        self.page_downloads = self._make_downloads_page()
        self.page_settings = self._make_settings_page()
        self.page_detail = self._make_detail_page()
        self.manga_page = MangaPage(self.store, self.pool)
        self.manga_page.toast_msg.connect(lambda msg, err: self.show_toast(msg, is_error=err))
        self.manga_page.reader_active.connect(lambda active: self.backdrop.set_animated(False if active else bool(self.store.settings.get("sakura_bg", True))))
        self.player_page = NativePlayerWidget()
        self.player_page.back_requested.connect(self._close_player)
        self.player_page.prev_requested.connect(lambda: self._step_episode(-1))
        self.player_page.next_requested.connect(lambda: self._step_episode(1))
        self.player_page.next_provider_requested.connect(self._switch_next_provider)
        self.player_page.external_requested.connect(self._open_current_external)
        self.player_page.fullscreen_toggled.connect(self._on_player_fs)
        self.player_page.progress_saved.connect(self._save_resume_ms)
        self._last_chosen_stream: Optional[StreamOption] = None
        self._last_stream_options: list[StreamOption] = []
        self._last_playing_ep: str = ""

        for p in (
            self.page_discover["root"],
            self.page_search["root"],
            self.page_history["root"],
            self.page_watchlist["root"],
            self.page_downloads["root"],
            self.page_settings["root"],
            self.page_detail["root"],
            self.player_page,
            self.manga_page,
        ):
            self.stack.addWidget(p)

        self._sidebar_ref = sidebar
        self._topbar_ref = topbar

        main.addWidget(right, 1)

    def navigate(self, key: str, animate: bool = True) -> None:
        for k, b in self.nav_buttons.items():
            active = k == key
            b.setProperty("active", "true" if active else "false")
            b.setIcon(svg_icon(self.nav_icons[k], ORANGE if active else MUTED, 16))
            b.style().unpolish(b)
            b.style().polish(b)
        mapping = {"discover": 0, "search": 1, "history": 2, "watchlist": 3, "downloads": 4, "settings": 5, "manga": 8}
        # Hide anime search topbar on Manga tab so there aren't TWO stacked search bars!
        if hasattr(self, "_topbar_ref"):
            self._topbar_ref.setVisible(key != "manga")
        # Pause sakura animation only when inside reader/player
        if key != "manga":
            self.backdrop.set_animated(bool(self.store.settings.get("sakura_bg", True)))
        if key in mapping:
            self._switch_page(mapping[key], animate=animate)
            self.store.settings["last_tab"] = key
        if key == "manga":
            self.manga_page.ensure_loaded()
        elif key == "history":
            self._render_history()
        elif key == "watchlist":
            self._render_watchlist()
        elif key == "downloads":
            self._render_downloads()
        elif key == "search":
            self._render_recent_chips()
            self.search_input.setFocus()

    def _switch_page(self, idx: int, animate: bool = True) -> None:
        # Avoid QGraphicsOpacityEffect ghosting over translucent ScrollAreas on Windows
        prev = self.stack.currentWidget()
        if prev and prev.graphicsEffect() is not None:
            prev.setGraphicsEffect(None)
        self.stack.setCurrentIndex(idx)
        cur = self.stack.currentWidget()
        if cur and cur.graphicsEffect() is not None:
            cur.setGraphicsEffect(None)
        cur.update()

    # ---- Discover Page ----
    def _make_discover_page(self) -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 26)
        v.setSpacing(16)

        # Full-bleed hero carousel (scoped stylesheet fixes Watch Now!)
        hero = BannerBackdrop(radius=16, min_h=252)
        hero.hide()
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(26, 22, 26, 22)
        hl.setSpacing(24)

        h_poster = QLabel()
        h_poster.setFixedSize(138, 200)
        h_poster.setStyleSheet("background: transparent;")
        hl.addWidget(h_poster)

        h_info = QVBoxLayout()
        h_info.setSpacing(7)
        h_tag = QLabel("SPOTLIGHT  ·  注目")
        h_tag.setStyleSheet(f'background: transparent; color: {SAKURA}; font-family: "{FONT_DISPLAY}", "{FONT_JP}"; font-size: 11px; font-weight: 800; letter-spacing: 1.4px;')
        h_info.addWidget(h_tag)
        h_title = QLabel("")
        h_title.setWordWrap(True)
        h_title.setMinimumWidth(100)
        h_title.setStyleSheet(f'background: transparent; font-family: "{FONT_DISPLAY}"; font-size: 22px; font-weight: 800; color: {TEXT};')
        h_info.addWidget(h_title)
        h_meta = QLabel("")
        h_meta.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-size: 12px; font-weight: 700;")
        h_info.addWidget(h_meta)
        h_desc = QLabel("")
        h_desc.setWordWrap(True)
        h_desc.setMinimumWidth(100)
        h_desc.setStyleSheet("background: transparent; color: #DDD8EA; font-size: 12.2px;")
        h_info.addWidget(h_desc, 1)

        h_btns = QHBoxLayout()
        h_btns.setSpacing(10)
        h_watch = QPushButton(" Watch Now")
        h_watch.setObjectName("primaryBtn")
        h_watch.setIcon(svg_icon("play", "#120B08", 14))
        h_watch.setMinimumWidth(138)
        h_btns.addWidget(h_watch)

        h_wl = QPushButton(" + Watchlist")
        h_wl.setObjectName("secondaryBtn")
        h_wl.setIcon(svg_icon("bookmark", TEXT, 14))
        h_btns.addWidget(h_wl)
        h_btns.addStretch(1)

        h_prev = QPushButton()
        h_prev.setObjectName("secondaryBtn")
        h_prev.setIcon(svg_icon("arrow_left", TEXT, 13))
        h_prev.setFixedSize(34, 34)
        h_prev.clicked.connect(lambda: self._step_hero(-1))
        h_btns.addWidget(h_prev)

        h_dots = QLabel("")
        h_dots.setStyleSheet(f"background: transparent; color: {ORANGE}; font-size: 13px; letter-spacing: 3px;")
        h_btns.addWidget(h_dots)

        h_next = QPushButton()
        h_next.setObjectName("secondaryBtn")
        h_next.setIcon(svg_icon("chevron_right", TEXT, 13))
        h_next.setFixedSize(34, 34)
        h_next.clicked.connect(lambda: self._step_hero(1))
        h_btns.addWidget(h_next)

        h_info.addLayout(h_btns)
        hl.addLayout(h_info, 1)
        v.addWidget(hero)

        # Genre chips
        gscroll = QScrollArea()
        gscroll.setWidgetResizable(True)
        gscroll.setFixedHeight(40)
        gscroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        gw = QWidget()
        grow = QHBoxLayout(gw)
        grow.setContentsMargins(0, 2, 0, 2)
        grow.setSpacing(6)
        for g in GENRES:
            gb = QPushButton(g or "All Genres")
            gb.setProperty("class", "chipBtn")
            gb.setProperty("active", "true" if g == "" else "false")
            gb.setCursor(Qt.PointingHandCursor)
            gb.clicked.connect(lambda _=False, gen=g: self._select_genre(gen))
            self.genre_btns[g] = gb
            grow.addWidget(gb)
        grow.addStretch(1)
        gscroll.setWidget(gw)
        v.addWidget(gscroll)

        # Top 10 This Season + Explicit AniList Attribution Badge!
        t10_hdr = QHBoxLayout()
        t10_lbl = QLabel("Top 10 This Season")
        t10_lbl.setProperty("class", "sectionTitle")
        t10_hdr.addWidget(t10_lbl)
        t10_jp = QLabel("人気ランキング")
        t10_jp.setProperty("class", "sectionJp")
        t10_hdr.addWidget(t10_jp)
        t10_hdr.addStretch(1)
        al_badge = QLabel("Ranking via AniList")
        al_badge.setObjectName("attributionBadge")
        t10_hdr.addWidget(al_badge)
        t10_hdr.addSpacing(8)
        t10_left = QPushButton()
        t10_left.setObjectName("secondaryBtn")
        t10_left.setIcon(svg_icon("arrow_left", TEXT, 12))
        t10_left.setFixedSize(30, 28)
        t10_hdr.addWidget(t10_left)
        t10_right = QPushButton()
        t10_right.setObjectName("secondaryBtn")
        t10_right.setIcon(svg_icon("chevron_right", TEXT, 12))
        t10_right.setFixedSize(30, 28)
        t10_hdr.addWidget(t10_right)
        v.addLayout(t10_hdr)

        t10_scroll = QScrollArea()
        t10_scroll.setWidgetResizable(True)
        t10_scroll.setFixedHeight(264)
        t10_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        t10_w = QWidget()
        t10_row = QHBoxLayout(t10_w)
        t10_row.setContentsMargins(0, 2, 10, 4)
        t10_row.setSpacing(6)
        t10_scroll.setWidget(t10_w)
        t10_left.clicked.connect(lambda: t10_scroll.horizontalScrollBar().setValue(t10_scroll.horizontalScrollBar().value() - 450))
        t10_right.clicked.connect(lambda: t10_scroll.horizontalScrollBar().setValue(t10_scroll.horizontalScrollBar().value() + 450))
        t10_scroll.hide()
        v.addWidget(t10_scroll)

        # Unique Second Showcase Feature: "Airing This Week" Live Schedule Strip!
        wk_hdr = QHBoxLayout()
        wk_lbl = QLabel("Airing This Week")
        wk_lbl.setProperty("class", "sectionTitle")
        wk_hdr.addWidget(wk_lbl)
        wk_jp = QLabel("週間放送")
        wk_jp.setProperty("class", "sectionJp")
        wk_hdr.addWidget(wk_jp)
        wk_hdr.addSpacing(12)
        day_names = ["Today", "Tomorrow", "+2d", "+3d", "+4d", "+5d", "+6d"]
        now_dt = datetime.now()
        for di in range(7):
            if di >= 2:
                dn = datetime.fromtimestamp(now_dt.timestamp() + di * 86400).strftime("%a")
            else:
                dn = day_names[di]
            db = QPushButton(dn)
            db.setProperty("class", "chipBtn")
            db.setProperty("active", "true" if di == 0 else "false")
            db.setCursor(Qt.PointingHandCursor)
            db.clicked.connect(lambda _=False, idx=di: self._select_day(idx))
            self.day_btns[di] = db
            wk_hdr.addWidget(db)
        wk_hdr.addStretch(1)
        wk_al = QLabel("Schedule via AniList")
        wk_al.setObjectName("attributionBadge")
        wk_hdr.addWidget(wk_al)
        v.addLayout(wk_hdr)

        wk_scroll = QScrollArea()
        wk_scroll.setWidgetResizable(True)
        wk_scroll.setFixedHeight(104)
        wk_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        wk_w = QWidget()
        wk_row = QHBoxLayout(wk_w)
        wk_row.setContentsMargins(0, 2, 10, 4)
        wk_row.setSpacing(10)
        wk_scroll.setWidget(wk_w)
        wk_scroll.hide()
        v.addWidget(wk_scroll)

        # Browse Grid Header
        top = QHBoxLayout()
        header = QLabel("Trending Now")
        header.setProperty("class", "sectionTitle")
        top.addWidget(header)
        count_lbl = QLabel("")
        count_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px; font-weight: 600; padding-left: 8px; background: transparent;")
        top.addWidget(count_lbl)
        top.addStretch(1)

        sort_box = QComboBox()
        sort_box.addItem("Trending", "TRENDING_DESC")
        sort_box.addItem("Popular", "POPULARITY_DESC")
        sort_box.addItem("Top Rated", "SCORE_DESC")
        sort_box.addItem("Newest", "START_DATE_DESC")
        sort_box.currentIndexChanged.connect(lambda: self._load_discover(reset=True))
        top.addWidget(sort_box)

        fmt_box = QComboBox()
        fmt_box.addItem("All Formats", "")
        fmt_box.addItem("TV", "TV")
        fmt_box.addItem("Movie", "MOVIE")
        fmt_box.addItem("OVA", "OVA")
        fmt_box.addItem("ONA", "ONA")
        fmt_box.currentIndexChanged.connect(lambda: self._load_discover(reset=True))
        top.addWidget(fmt_box)

        status_box = QComboBox()
        status_box.addItem("Any Status", "")
        status_box.addItem("Airing", "RELEASING")
        status_box.addItem("Finished", "FINISHED")
        status_box.currentIndexChanged.connect(lambda: self._load_discover(reset=True))
        top.addWidget(status_box)
        v.addLayout(top)

        gh = QWidget()
        grid = QGridLayout(gh)
        grid.setSpacing(16)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        v.addWidget(gh)

        empty = QLabel("")
        empty.setStyleSheet(f"color: {MUTED}; padding: 20px 0; background: transparent;")
        empty.hide()
        v.addWidget(empty)

        retry_btn = QPushButton(" Retry Loading")
        retry_btn.setObjectName("primaryBtn")
        retry_btn.setIcon(svg_icon("refresh", "#120B08", 14))
        retry_btn.setFixedWidth(160)
        retry_btn.clicked.connect(lambda: self._load_discover(reset=True))
        retry_btn.hide()
        v.addWidget(retry_btn, alignment=Qt.AlignCenter)

        bottom_btns = QHBoxLayout()
        more_btn = QPushButton("Load More")
        more_btn.setObjectName("secondaryBtn")
        more_btn.setFixedWidth(150)
        more_btn.clicked.connect(lambda: self._load_discover(reset=False))
        more_btn.hide()
        bottom_btns.addStretch(1)
        bottom_btns.addWidget(more_btn)
        top_btn = QPushButton("Back to Top")
        top_btn.setObjectName("secondaryBtn")
        top_btn.setFixedWidth(120)
        top_btn.clicked.connect(lambda: scroll.verticalScrollBar().setValue(0))
        bottom_btns.addWidget(top_btn)
        bottom_btns.addStretch(1)
        v.addLayout(bottom_btns)
        v.addStretch(1)
        scroll.setWidget(c)

        return {
            "root": scroll, "grid": grid, "empty": empty, "header": header,
            "count_lbl": count_lbl, "retry_btn": retry_btn,
            "t10_scroll": t10_scroll, "t10_row": t10_row,
            "wk_scroll": wk_scroll, "wk_row": wk_row,
            "sort": sort_box, "fmt": fmt_box, "status": status_box, "more": more_btn,
            "hero": hero, "h_poster": h_poster, "h_title": h_title, "h_meta": h_meta,
            "h_desc": h_desc, "h_watch": h_watch, "h_wl": h_wl, "h_dots": h_dots,
        }

    def _select_genre(self, genre: str) -> None:
        self.active_genre = genre
        for g, b in self.genre_btns.items():
            b.setProperty("active", "true" if g == genre else "false")
            b.style().unpolish(b)
            b.style().polish(b)
        self.page_discover["header"].setText(f"{genre} Anime" if genre else "Trending Now")
        self._load_discover(reset=True)

    def _select_day(self, day_idx: int) -> None:
        self.active_day = day_idx
        for di, b in self.day_btns.items():
            b.setProperty("active", "true" if di == day_idx else "false")
            b.style().unpolish(b)
            b.style().polish(b)
        self._render_weekly()

    def _load_weekly(self) -> None:
        w = Worker(self.client.get_weekly_schedule)
        w.signals.result.connect(self._on_weekly)
        self.pool.start(w)

    def _on_weekly(self, entries: list[AiringEntry]) -> None:
        self.weekly_entries = entries
        self._render_weekly()

    def _render_weekly(self) -> None:
        pd = self.page_discover
        row: QHBoxLayout = pd["wk_row"]
        clear_layout(row)
        shown = [e for e in self.weekly_entries if e.day_index == self.active_day][:16]
        if not shown:
            lbl = QLabel("No releases listed for this day yet.")
            lbl.setStyleSheet(f"color: {MUTED}; background: transparent; padding: 12px;")
            row.addWidget(lbl)
        else:
            for e in shown:
                ac = AiringCard(e, self.pool, self.store.settings)
                ac.clicked.connect(self.open_detail)
                row.addWidget(ac)
        row.addStretch(1)
        pd["wk_scroll"].setVisible(bool(self.weekly_entries))

    def _step_hero(self, delta: int) -> None:
        if not self.hero_items or self.stack.currentIndex() != 0:
            return
        self.hero_idx = (self.hero_idx + delta) % len(self.hero_items)
        self._render_hero()

    def _render_hero(self) -> None:
        if not self.hero_items:
            return
        anime = self.hero_items[self.hero_idx]
        pd = self.page_discover
        # Truncate long hero titles cleanly so carousel controls never clip off-screen
        raw_t = anime.title
        pd["h_title"].setText((raw_t[:68] + "...") if len(raw_t) > 71 else raw_t)
        meta = [x for x in [
            f"Score {anime.score}%" if anime.score else "",
            str(anime.season_year) if anime.season_year else "",
            anime.format,
            " · ".join(anime.genres[:3]),
        ] if x]
        pd["h_meta"].setText("   ·   ".join(meta))
        pd["h_desc"].setText((anime.description[:210] + "...") if len(anime.description) > 210 else anime.description)
        pd["h_dots"].setText(" ".join("●" if i == self.hero_idx else "○" for i in range(len(self.hero_items))))

        try:
            pd["h_watch"].clicked.disconnect()
        except Exception:
            pass
        try:
            pd["h_wl"].clicked.disconnect()
        except Exception:
            pass
        pd["h_watch"].clicked.connect(lambda: self.open_detail(anime))
        in_wl = self.store.is_in_watchlist(anime)
        pd["h_wl"].setText(" In Watchlist" if in_wl else " + Watchlist")
        pd["h_wl"].clicked.connect(lambda: (self.store.set_watchlist_status(anime, None if in_wl else "Plan to Watch"), self._render_hero()))

        proxy = self.store.settings.get("proxy_url", "")
        verify = bool(self.store.settings.get("verify_ssl", True))
        pd["hero"].clear_banner(anime.cover_color or ORANGE)
        if anime.banner_url or anime.cover_url:
            wb = Worker(fetch_image_bytes, anime.banner_url or anime.cover_url, proxy, verify)
            wb.signals.result.connect(lambda d, col=anime.cover_color: pd["hero"].set_banner(d, col or ORANGE))
            self.pool.start(wb)
        if anime.cover_url:
            wp = Worker(fetch_image_bytes, anime.cover_url, proxy, verify)
            wp.signals.result.connect(lambda d: pd["h_poster"].setPixmap(rounded_cover_pixmap(d, 138, 200, 10)) if d else None)
            self.pool.start(wp)
        pd["hero"].show()

    def _surprise_me(self) -> None:
        self._begin_load()
        self.show_toast("Rolling a fresh random anime...")
        w = Worker(self.client.random_anime)
        w.signals.result.connect(lambda a: (self._end_load(), self.open_detail(a)))
        w.signals.error.connect(self._on_net_error)
        self.pool.start(w)

    def _reset_search(self) -> None:
        self.search_input.clear()
        self.search_raw_items = []
        self.search_items = []
        self.navigate("discover")

    # ---- Search / History / Watchlist Pages ----
    def _make_search_page(self) -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)
        hdr = QHBoxLayout()
        header = QLabel("Search Results")
        header.setProperty("class", "sectionTitle")
        hdr.addWidget(header)
        hdr.addStretch(1)
        group_chk = QCheckBox("Group Seasons & Extras")
        group_chk.setChecked(True)
        group_chk.setStyleSheet("background: transparent; font-weight: 600;")
        group_chk.toggled.connect(self._refresh_search_display)
        hdr.addWidget(group_chk)
        v.addLayout(hdr)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        v.addLayout(chips)
        lfilter = QLineEdit()
        lfilter.setProperty("class", "field")
        lfilter.setPlaceholderText("Filter loaded results by title or year...")
        lfilter.setMaximumWidth(340)
        lfilter.textChanged.connect(self._apply_local_search_filter)
        v.addWidget(lfilter)
        gh = QWidget()
        grid = QGridLayout(gh)
        grid.setSpacing(16)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        v.addWidget(gh)
        empty = QLabel("Type a title above and press Enter.")
        empty.setStyleSheet(f"color: {MUTED}; padding: 20px 0; background: transparent;")
        v.addWidget(empty)
        v.addStretch(1)
        scroll.setWidget(c)
        return {"root": scroll, "header": header, "chips": chips, "lfilter": lfilter, "group_chk": group_chk, "grid": grid, "empty": empty}

    def _make_simple_grid_page(self, title: str, jp: str = "") -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)
        hr = QHBoxLayout()
        h = QLabel(title)
        h.setProperty("class", "sectionTitle")
        hr.addWidget(h)
        if jp:
            jl = QLabel(jp)
            jl.setProperty("class", "sectionJp")
            hr.addWidget(jl)
        hr.addStretch(1)
        v.addLayout(hr)
        gh = QWidget()
        grid = QGridLayout(gh)
        grid.setSpacing(16)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        v.addWidget(gh)
        empty = QLabel("")
        empty.setStyleSheet(f"color: {MUTED}; padding: 24px 0; background: transparent;")
        empty.hide()
        v.addWidget(empty)
        v.addStretch(1)
        scroll.setWidget(c)
        return {"root": scroll, "grid": grid, "empty": empty}

    def _make_watchlist_page(self) -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)
        top = QHBoxLayout()
        h = QLabel("Watchlist")
        h.setProperty("class", "sectionTitle")
        top.addWidget(h)
        jl = QLabel("マイリスト")
        jl.setProperty("class", "sectionJp")
        top.addWidget(jl)
        top.addStretch(1)
        wl_filter = QComboBox()
        wl_filter.addItem("All Lists", "")
        for s in WATCHLIST_STATUSES:
            wl_filter.addItem(s, s)
        wl_filter.currentIndexChanged.connect(self._render_watchlist)
        top.addWidget(wl_filter)
        v.addLayout(top)
        gh = QWidget()
        grid = QGridLayout(gh)
        grid.setSpacing(16)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        v.addWidget(gh)
        empty = QLabel("")
        empty.setStyleSheet(f"color: {MUTED}; padding: 24px 0; background: transparent;")
        empty.hide()
        v.addWidget(empty)
        v.addStretch(1)
        scroll.setWidget(c)
        return {"root": scroll, "grid": grid, "empty": empty, "filter": wl_filter}

    # ---- Downloads Page ----
    def _make_downloads_page(self) -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(12)
        top = QHBoxLayout()
        h = QLabel("Downloads")
        h.setProperty("class", "sectionTitle")
        top.addWidget(h)
        top.addSpacing(12)
        disk_ico = QLabel()
        disk_ico.setPixmap(svg_pixmap("hard_drive", ORANGE, 15))
        disk_ico.setStyleSheet("background: transparent;")
        top.addWidget(disk_ico)
        disk_lbl = QLabel("")
        disk_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px; font-weight: 600; background: transparent;")
        top.addWidget(disk_lbl)
        top.addStretch(1)
        clean_btn = QPushButton(" Clean Expired")
        clean_btn.setObjectName("secondaryBtn")
        clean_btn.setIcon(svg_icon("trash", ORANGE, 13))
        clean_btn.clicked.connect(self._clean_expired_now)
        top.addWidget(clean_btn)
        open_btn = QPushButton(" Open Folder")
        open_btn.setObjectName("secondaryBtn")
        open_btn.setIcon(svg_icon("folder", TEXT, 13))
        open_btn.clicked.connect(lambda: _open_folder(self.store.settings["download_dir"]))
        top.addWidget(open_btn)
        v.addLayout(top)
        active_header = QLabel("Active Downloads")
        active_header.setStyleSheet(f"color: {ORANGE_LIGHT}; font-size: 13px; font-weight: 800; background: transparent;")
        active_header.hide()
        v.addWidget(active_header)
        active_box = QVBoxLayout()
        active_box.setSpacing(6)
        v.addLayout(active_box)
        series_box = QVBoxLayout()
        series_box.setSpacing(12)
        v.addLayout(series_box)
        hint = QLabel("No downloaded anime yet. Downloads automatically group by series with per-anime auto-delete policies!")
        hint.setStyleSheet(f"color: {MUTED}; font-size: 13px; padding: 20px 0; background: transparent;")
        v.addWidget(hint)
        v.addStretch(1)
        scroll.setWidget(c)
        return {"root": scroll, "disk_lbl": disk_lbl, "active_header": active_header, "active_box": active_box, "series_box": series_box, "hint": hint}

    def _clean_expired_now(self) -> None:
        removed, freed = self.store.cleanup_expired_downloads()
        self._render_downloads()
        self.show_toast(f"Cleaned {removed} expired episode(s) ({format_bytes(freed)} freed).")

    def _render_downloads(self) -> None:
        pd = self.page_downloads
        sbox: QVBoxLayout = pd["series_box"]
        clear_layout(sbox)
        groups: dict[str, list[dict]] = {}
        total_bytes = 0
        for d in self.store.data.get("downloads", []):
            fp = d.get("path") or ""
            if fp and Path(fp).exists():
                groups.setdefault(d["title"], []).append(d)
                total_bytes += Path(fp).stat().st_size
        pd["disk_lbl"].setText(f"{len(groups)} series  ·  {format_bytes(total_bytes)} used")
        pd["hint"].setVisible(not groups and pd["active_box"].count() == 0)
        for title in sorted(groups.keys()):
            entries = groups[title]
            cover = next((e.get("cover_url", "") for e in entries if e.get("cover_url")), "")
            card = SeriesDownloadCard(title, entries, cover, self.store.get_retention_days(title), self.pool, self.store.settings)
            card.play_file.connect(self._play_local_native)
            card.retention_changed.connect(lambda t, d: (self.store.set_retention_days(t, d), self.show_toast(f"{t}: {'Never delete' if d==0 else f'Auto-delete after {d}d'}")))
            card.delete_series.connect(self._on_delete_series)
            sbox.addWidget(card)

    def _on_delete_series(self, title: str) -> None:
        if QMessageBox.question(self, "Delete Series Downloads", f"Delete all downloaded episodes of '{title}' from disk?") != QMessageBox.Yes:
            return
        n = self.store.delete_anime_downloads(title)
        self._render_downloads()
        self.show_toast(f"Deleted {n} episode(s) of {title}.")

    # ---- Settings Page ----
    def _make_settings_page(self) -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(26, 20, 26, 26)
        v.setSpacing(14)
        h = QLabel("Settings")
        h.setProperty("class", "sectionTitle")
        v.addWidget(h)

        p1 = QFrame()
        p1.setObjectName("panel")
        pl1 = QVBoxLayout(p1)
        pl1.setContentsMargins(18, 16, 18, 16)
        pl1.setSpacing(10)
        lbl1 = QLabel("Playback, Visuals & Speed")
        lbl1.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-weight: 800;")
        pl1.addWidget(lbl1)

        def _row(lay, label: str, widget: QWidget, extra: Optional[QWidget] = None) -> None:
            r = QHBoxLayout()
            l = QLabel(label)
            l.setMinimumWidth(175)
            l.setStyleSheet("background: transparent;")
            r.addWidget(l)
            r.addWidget(widget, 1)
            if extra:
                r.addWidget(extra)
            lay.addLayout(r)

        self.set_mode = QComboBox()
        self.set_mode.addItems(["sub", "dub"])
        self.set_mode.setCurrentText(self.store.settings.get("mode", "sub"))
        self.set_mode.currentTextChanged.connect(self._save_settings)
        _row(pl1, "Default Audio Mode", self.set_mode)

        self.set_quality = QComboBox()
        self.set_quality.addItems(["best", "1080p", "720p", "480p", "360p", "worst"])
        self.set_quality.setCurrentText(self.store.settings.get("quality", "best"))
        self.set_quality.currentTextChanged.connect(self._save_settings)
        _row(pl1, "Default Video Quality", self.set_quality)

        self.set_provider = QLineEdit(self.store.settings.get("preferred_provider", "auto"))
        self.set_provider.setProperty("class", "field")
        self.set_provider.editingFinished.connect(self._save_settings)
        _row(pl1, "Preferred Provider", self.set_provider)

        self.set_density = QComboBox()
        self.set_density.addItems(["compact", "normal", "large"])
        self.set_density.setCurrentText(self.store.settings.get("grid_density", "normal"))
        self.set_density.currentTextChanged.connect(self._save_settings)
        _row(pl1, "Grid Card Density", self.set_density)

        self.set_dl_threads = QComboBox()
        for thr in (8, 16, 20, 24):
            self.set_dl_threads.addItem(f"{thr} threads", thr)
        self.set_dl_threads.setCurrentIndex(max(0, self.set_dl_threads.findData(int(self.store.settings.get("dl_threads", 20)))))
        self.set_dl_threads.currentIndexChanged.connect(self._save_settings)
        _row(pl1, "Download Speed Threads", self.set_dl_threads)

        self.set_sakura = QCheckBox("Animated Japanese Twilight & Sakura Petals")
        self.set_sakura.setChecked(bool(self.store.settings.get("sakura_bg", True)))
        self.set_sakura.setStyleSheet("background: transparent;")
        self.set_sakura.toggled.connect(self._save_settings)
        pl1.addWidget(self.set_sakura)

        self.set_dl = QLineEdit(self.store.settings.get("download_dir", ""))
        self.set_dl.setProperty("class", "field")
        self.set_dl.editingFinished.connect(self._save_settings)
        b_dl = QPushButton("Browse")
        b_dl.setObjectName("secondaryBtn")
        b_dl.clicked.connect(self._browse_dl_dir)
        _row(pl1, "Download Folder", self.set_dl, b_dl)

        self.set_player = QLineEdit(self.store.settings.get("player_path", ""))
        self.set_player.setProperty("class", "field")
        self.set_player.editingFinished.connect(self._save_settings)
        b_pl = QPushButton("Browse")
        b_pl.setObjectName("secondaryBtn")
        b_pl.clicked.connect(self._browse_player)
        _row(pl1, "Player (.exe)", self.set_player, b_pl)

        self.set_pflags = QLineEdit(self.store.settings.get("player_flags", ""))
        self.set_pflags.setProperty("class", "field")
        self.set_pflags.setPlaceholderText("e.g. --fullscreen --volume=80")
        self.set_pflags.editingFinished.connect(self._save_settings)
        _row(pl1, "Extra Player Flags", self.set_pflags)
        v.addWidget(p1)

        p2 = QFrame()
        p2.setObjectName("panel")
        pl2 = QVBoxLayout(p2)
        pl2.setContentsMargins(18, 16, 18, 16)
        pl2.setSpacing(10)
        lbl2 = QLabel("Network & Fortinet Failover")
        lbl2.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-weight: 800;")
        pl2.addWidget(lbl2)
        self.set_mirror = QLineEdit(self.store.settings.get("mirror_url", DEFAULT_MIRURO_BASE))
        self.set_mirror.setProperty("class", "field")
        self.set_mirror.editingFinished.connect(self._save_settings)
        _row(pl2, "Miruro Mirror URL", self.set_mirror)
        self.set_proxy = QLineEdit(self.store.settings.get("proxy_url", ""))
        self.set_proxy.setProperty("class", "field")
        self.set_proxy.setPlaceholderText("Optional: http://host:port or socks5://127.0.0.1:1080")
        self.set_proxy.editingFinished.connect(self._save_settings)
        _row(pl2, "Proxy URL", self.set_proxy)
        checks = QHBoxLayout()
        self.set_doh = QCheckBox("Use DoH in diagnostics")
        self.set_doh.setChecked(bool(self.store.settings.get("use_doh", True)))
        self.set_doh.setStyleSheet("background: transparent;")
        self.set_doh.toggled.connect(self._save_settings)
        checks.addWidget(self.set_doh)
        self.set_verify = QCheckBox("Strict SSL Verification")
        self.set_verify.setChecked(bool(self.store.settings.get("verify_ssl", True)))
        self.set_verify.setStyleSheet("background: transparent;")
        self.set_verify.toggled.connect(self._save_settings)
        checks.addWidget(self.set_verify)
        checks.addStretch(1)
        pl2.addLayout(checks)
        diag_row = QHBoxLayout()
        diag_btn = QPushButton(" Run Network Diagnostics")
        diag_btn.setObjectName("secondaryBtn")
        diag_btn.setIcon(svg_icon("shield", ORANGE, 15))
        diag_btn.clicked.connect(self._run_diagnostics)
        diag_row.addWidget(diag_btn)
        self.diag_out = QLabel("")
        self.diag_out.setWordWrap(True)
        self.diag_out.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11.5px;")
        diag_row.addWidget(self.diag_out, 1)
        pl2.addLayout(diag_row)
        v.addWidget(p2)

        mrow = QHBoxLayout()
        for txt, ico, fn in [
            (" Export Backup", "backup", self._export_backup),
            (" Import Backup", "folder", self._import_backup),
            (" Clear Image Cache", "trash", lambda: self.show_toast(f"Cleared {clear_image_cache()} cached images.")),
            (" Clear History", "trash", self._clear_history),
        ]:
            b = QPushButton(txt)
            b.setObjectName("secondaryBtn")
            b.setIcon(svg_icon(ico, RED if "History" in txt else TEXT, 14))
            b.clicked.connect(fn)
            mrow.addWidget(b)
        mrow.addStretch(1)
        v.addLayout(mrow)
        v.addStretch(1)
        scroll.setWidget(c)
        return {"root": scroll}

    # ---- Show Detail Page (Season Switcher + Chunked Named Episode Rows!) ----
    def _make_detail_page(self) -> dict:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        c = QWidget()
        v = QVBoxLayout(c)
        v.setContentsMargins(24, 16, 24, 26)
        v.setSpacing(14)

        top_nav = QHBoxLayout()
        back_btn = QPushButton(" Back")
        back_btn.setObjectName("secondaryBtn")
        back_btn.setIcon(svg_icon("arrow_left", TEXT, 14))
        back_btn.setMinimumWidth(98)
        back_btn.clicked.connect(lambda: self.navigate("discover"))
        top_nav.addWidget(back_btn)
        air_btn = QPushButton(" Schedule")
        air_btn.setObjectName("secondaryBtn")
        air_btn.setIcon(svg_icon("calendar", ORANGE, 14))
        air_btn.clicked.connect(self._check_schedule)
        top_nav.addWidget(air_btn)
        copy_btn = QPushButton(" Copy Stream URL")
        copy_btn.setObjectName("secondaryBtn")
        copy_btn.setIcon(svg_icon("copy", TEXT, 14))
        copy_btn.clicked.connect(self._copy_stream_url)
        top_nav.addWidget(copy_btn)
        self.air_lbl = QLabel("")
        self.air_lbl.setStyleSheet(f"color: {ORANGE_LIGHT}; font-size: 12px; font-weight: 600; background: transparent;")
        top_nav.addWidget(self.air_lbl, 1)
        v.addLayout(top_nav)

        banner = BannerBackdrop(radius=16, min_h=276)
        hl = QHBoxLayout(banner)
        hl.setContentsMargins(24, 22, 24, 22)
        hl.setSpacing(24)
        poster = QLabel()
        poster.setFixedSize(172, 248)
        poster.setAlignment(Qt.AlignCenter)
        poster.setStyleSheet(f"background: {GLASS_CARD}; border-radius: 10px;")
        poster.setPixmap(svg_pixmap("image", MUTED, 32))
        hl.addWidget(poster)

        mc = QVBoxLayout()
        mc.setSpacing(8)
        title = QLabel("")
        title.setWordWrap(True)
        title.setStyleSheet(f'background: transparent; font-family: "{FONT_DISPLAY}"; font-size: 26px; font-weight: 800; color: {TEXT};')
        mc.addWidget(title)
        pills = QLabel("")
        pills.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-size: 12px; font-weight: 700;")
        mc.addWidget(pills)
        genres_lbl = QLabel("")
        genres_lbl.setStyleSheet(f"background: transparent; color: {SAKURA_SOFT}; font-size: 11.5px; font-weight: 600;")
        mc.addWidget(genres_lbl)
        desc = QLabel("")
        desc.setWordWrap(True)
        desc.setStyleSheet("background: transparent; color: #DDD8EA; font-size: 12.6px;")
        mc.addWidget(desc, 1)

        r1 = QHBoxLayout()
        r1.setSpacing(8)
        play_main = QPushButton(" Watch")
        play_main.setObjectName("primaryBtn")
        play_main.setIcon(svg_icon("play", "#120B08", 14))
        r1.addWidget(play_main)
        wl_box = QComboBox()
        wl_box.addItem("Not in List", "")
        for s in WATCHLIST_STATUSES:
            wl_box.addItem(s, s)
        wl_box.currentIndexChanged.connect(self._on_wl_changed)
        r1.addWidget(wl_box)
        pin_btn = QPushButton()
        pin_btn.setObjectName("secondaryBtn")
        pin_btn.setIcon(svg_icon("pin", MUTED, 14))
        pin_btn.setFixedWidth(36)
        pin_btn.clicked.connect(self._toggle_pin)
        r1.addWidget(pin_btn)
        mode_box = QComboBox()
        mode_box.addItems(["sub", "dub"])
        r1.addWidget(mode_box)
        q_box = QComboBox()
        q_box.addItems(["best", "1080p", "720p", "480p", "360p", "worst"])
        r1.addWidget(q_box)
        r1.addStretch(1)
        mc.addLayout(r1)

        r2 = QHBoxLayout()
        r2.setSpacing(8)
        prov_ico = QLabel()
        prov_ico.setPixmap(svg_pixmap("server", ORANGE, 15))
        prov_ico.setStyleSheet("background: transparent;")
        r2.addWidget(prov_ico)
        prov_box = QComboBox()
        prov_box.addItem("Provider: Auto (Failover ON)", "auto")
        prov_box.setMinimumWidth(205)
        r2.addWidget(prov_box)
        fp_btn = QPushButton(" Load Providers")
        fp_btn.setObjectName("secondaryBtn")
        fp_btn.setIcon(svg_icon("activity", TEXT, 14))
        fp_btn.clicked.connect(self._load_providers_for_current)
        r2.addWidget(fp_btn)
        dl_range_btn = QPushButton(" Download Range")
        dl_range_btn.setObjectName("secondaryBtn")
        dl_range_btn.setIcon(svg_icon("download", ORANGE, 14))
        dl_range_btn.clicked.connect(self._download_range_dialog)
        r2.addWidget(dl_range_btn)
        r2.addStretch(1)
        mc.addLayout(r2)
        hl.addLayout(mc, 1)
        v.addWidget(banner)

        # Season / Extras Switcher (for grouped franchises like Kaguya-sama!)
        season_scroll = QScrollArea()
        season_scroll.setWidgetResizable(True)
        season_scroll.setFixedHeight(42)
        season_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sw = QWidget()
        season_row = QHBoxLayout(sw)
        season_row.setContentsMargins(0, 2, 0, 2)
        season_row.setSpacing(7)
        season_scroll.setWidget(sw)
        season_scroll.hide()
        v.addWidget(season_scroll)

        # Episode toolbar
        ep_bar = QHBoxLayout()
        ep_header = QLabel("Episodes")
        ep_header.setProperty("class", "sectionTitle")
        ep_bar.addWidget(ep_header)
        ep_bar.addSpacing(8)
        self.ep_filter = QComboBox()
        self.ep_filter.addItems(["All Episodes", "Unwatched Only"])
        self.ep_filter.currentIndexChanged.connect(self._render_episode_list)
        ep_bar.addWidget(self.ep_filter)
        self.ep_chunk_box = QComboBox()
        self.ep_chunk_box.setMinimumWidth(120)
        self.ep_chunk_box.currentIndexChanged.connect(self._on_chunk_changed)
        ep_bar.addWidget(self.ep_chunk_box)
        self.ep_search = QLineEdit()
        self.ep_search.setProperty("class", "field")
        self.ep_search.setPlaceholderText("Find ep name or #...")
        self.ep_search.setFixedWidth(180)
        self.ep_search.textChanged.connect(self._render_episode_list)
        ep_bar.addWidget(self.ep_search)
        mark_all = QPushButton("Mark All")
        mark_all.setObjectName("secondaryBtn")
        mark_all.clicked.connect(self._mark_all_watched)
        ep_bar.addWidget(mark_all)
        rst_btn = QPushButton("Reset")
        rst_btn.setObjectName("secondaryBtn")
        rst_btn.clicked.connect(self._reset_progress)
        ep_bar.addWidget(rst_btn)
        ep_bar.addStretch(1)
        self.ep_progress_lbl = QLabel("")
        self.ep_progress_lbl.setStyleSheet(f"color: {SAKURA_SOFT}; font-size: 12px; font-weight: 700; background: transparent;")
        ep_bar.addWidget(self.ep_progress_lbl)
        v.addLayout(ep_bar)

        ep_loading = QLabel("Loading episodes & titles...")
        ep_loading.setStyleSheet(f"color: {MUTED}; background: transparent;")
        v.addWidget(ep_loading)

        ep_list_lay = QVBoxLayout()
        ep_list_lay.setSpacing(8)
        v.addLayout(ep_list_lay)
        v.addStretch(1)
        scroll.setWidget(c)

        return {
            "root": scroll, "banner": banner, "poster": poster, "title": title, "pills": pills,
            "genres": genres_lbl, "desc": desc, "play_main": play_main, "wl_box": wl_box,
            "pin_btn": pin_btn, "mode_box": mode_box, "q_box": q_box, "prov_box": prov_box,
            "season_scroll": season_scroll, "season_row": season_row,
            "ep_loading": ep_loading, "ep_list_lay": ep_list_lay,
        }

    # ---- Grid Rendering ----
    def _populate_grid(self, page: dict, items: list[tuple[AnimeInfo, str, bool]], empty_msg: str = "No anime found.") -> None:
        grid: QGridLayout = page["grid"]
        clear_layout(grid)
        if not items:
            page["empty"].setText(empty_msg)
            page["empty"].show()
            return
        page["empty"].hide()
        density = self.store.settings.get("grid_density", "normal")
        step = DENSITY_SPECS.get(density, DENSITY_SPECS["normal"])[2]
        cols = max(3, (self.width() - 290) // step)
        for idx, (anime, sub, pinned) in enumerate(items):
            wc = len(self.store.get_watched_episodes(anime))
            card = AnimeCard(anime, self.pool, self.store.settings, sub, watched_count=wc, pinned=pinned)
            card.clicked.connect(self.open_detail)
            grid.addWidget(card, idx // cols, idx % cols)

    # ---- Discover / Search Data ----
    def _load_discover(self, reset: bool = True) -> None:
        if reset:
            self.discover_page = 1
            self.discover_items = []
        else:
            self.discover_page += 1
        sort = self.page_discover["sort"].currentData()
        fmt = self.page_discover["fmt"].currentData()
        status = self.page_discover["status"].currentData()
        genre = self.active_genre
        pg = self.discover_page
        self._begin_load()
        w = Worker(self.client.browse, "", sort, fmt, status, "", pg, genre)
        w.signals.result.connect(lambda items: self._on_discover(items, reset))
        w.signals.error.connect(self._on_net_error)
        self.pool.start(w)

    def _on_discover(self, items: list[AnimeInfo], reset: bool) -> None:
        self._end_load()
        pd = self.page_discover
        pd["retry_btn"].hide()
        if reset:
            self.discover_items = items
            self.hero_items = items[:5]
            self.hero_idx = 0
            if self.hero_items:
                self._render_hero()
            trow: QHBoxLayout = pd["t10_row"]
            clear_layout(trow)
            top10 = items[:10]
            if top10:
                for rk, an in enumerate(top10, start=1):
                    rc = RankedCard(rk, an, self.pool, self.store.settings)
                    rc.clicked.connect(self.open_detail)
                    trow.addWidget(rc)
                trow.addStretch(1)
                pd["t10_scroll"].show()
            else:
                pd["t10_scroll"].hide()
        else:
            seen = {a.id for a in self.discover_items}
            self.discover_items.extend([a for a in items if a.id not in seen])
        pd["count_lbl"].setText(f"{len(self.discover_items)} titles")
        self._populate_grid(pd, [(a, "", False) for a in self.discover_items], "No anime found.")
        pd["more"].setVisible(len(items) >= 12)

    def _on_net_error(self, err: str) -> None:
        self._end_load()
        if not self.discover_items and self.stack.currentIndex() == 0:
            self.page_discover["retry_btn"].show()
        self.show_toast(err, is_error=True, ms=7500)

    def _do_search(self, query_override: Optional[str] = None) -> None:
        q = (query_override if query_override is not None else self.search_input.text()).strip()
        if not q:
            return
        self.search_input.setText(q)
        self.store.add_recent_search(q)
        self.navigate("search")
        self.page_search["header"].setText(f'Search: "{q}"')
        self._begin_load()
        w = Worker(self.client.search, q)
        w.signals.result.connect(self._on_search)
        w.signals.error.connect(self._on_net_error)
        self.pool.start(w)

    def _on_search(self, items: list[AnimeInfo]) -> None:
        self._end_load()
        self.search_raw_items = items
        self.page_search["lfilter"].clear()
        self._refresh_search_display()

    def _refresh_search_display(self) -> None:
        grouped = self.page_search["group_chk"].isChecked()
        self.search_items = group_franchises(self.search_raw_items) if grouped else list(self.search_raw_items)
        self._apply_local_search_filter(self.page_search["lfilter"].text())

    def _apply_local_search_filter(self, txt: str) -> None:
        q = txt.strip().lower()
        flt = [a for a in self.search_items if not q or q in a.title.lower() or q in a.romaji.lower() or (a.season_year and q in str(a.season_year))]
        self._populate_grid(self.page_search, [(a, "", False) for a in flt], "No matches in current results.")

    def _render_recent_chips(self) -> None:
        row: QHBoxLayout = self.page_search["chips"]
        clear_layout(row)
        rec = self.store.data.get("recent_searches", [])
        if not rec:
            return
        lbl = QLabel("Recent:")
        lbl.setStyleSheet(f"color: {MUTED}; font-size: 11.5px; background: transparent;")
        row.addWidget(lbl)
        for q in rec[:7]:
            b = QPushButton(q)
            b.setProperty("class", "chipBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, text=q: self._do_search(text))
            row.addWidget(b)
        row.addStretch(1)

    def _render_history(self) -> None:
        items = [(AnimeInfo.from_dict(h["anime"]), f"Last: Ep {h['episode']} · {h.get('mode','sub').upper()}", False) for h in self.store.data.get("history", [])]
        self._populate_grid(self.page_history, items, "Nothing watched yet.")

    def _render_watchlist(self) -> None:
        flt = self.page_watchlist["filter"].currentData()
        rows = []
        for d in self.store.data.get("watchlist", []):
            st = d.get("wl_status", "Watching")
            if flt and st != flt:
                continue
            rows.append((AnimeInfo.from_dict(d), st, bool(d.get("pinned", False))))
        rows.sort(key=lambda t: not t[2])
        self._populate_grid(self.page_watchlist, rows, "No shows in this list yet.")

    # ---- Show Detail ----
    def open_detail(self, anime: AnimeInfo, season_pool: Optional[list[AnimeInfo]] = None) -> None:
        self.current_anime = anime
        if season_pool is not None:
            self.current_seasons = season_pool
        elif anime.seasons:
            self.current_seasons = list(anime.seasons)
        else:
            self.current_seasons = [anime]
        self.current_episodes = []
        self.current_ep_chunk = 0
        self.last_stream_url = ""
        self.air_lbl.setText("")
        p = self.page_detail
        p["title"].setText(anime.title)
        meta = [x for x in [
            f"Score {anime.score}%" if anime.score else "",
            str(anime.season_year) if anime.season_year else "",
            anime.format,
            anime.status,
            f"{anime.ep_count} Eps" if anime.ep_count else "",
            "SUB & DUB" if anime.dub_count > 0 else "SUB",
        ] if x]
        p["pills"].setText("   ·   ".join(meta))
        p["genres"].setText("   ·   ".join(anime.genres[:5]))
        p["desc"].setText(anime.description or "No synopsis available.")
        p["poster"].setPixmap(svg_pixmap("image", MUTED, 32))
        p["banner"].clear_banner(anime.cover_color or ORANGE)
        self.ep_search.clear()
        self._render_season_pills()

        proxy = self.store.settings.get("proxy_url", "")
        verify = bool(self.store.settings.get("verify_ssl", True))
        if anime.banner_url or anime.cover_url:
            wb = Worker(fetch_image_bytes, anime.banner_url or anime.cover_url, proxy, verify)
            wb.signals.result.connect(lambda d, col=anime.cover_color: p["banner"].set_banner(d, col or ORANGE))
            self.pool.start(wb)
        if anime.cover_url or anime.banner_url:
            wp = Worker(fetch_image_bytes, anime.cover_url or anime.banner_url, proxy, verify)
            wp.signals.result.connect(lambda d: p["poster"].setPixmap(rounded_cover_pixmap(d, 172, 248, 10)) if d else None)
            self.pool.start(wp)

        p["mode_box"].setCurrentText(self.store.settings.get("mode", "sub"))
        p["q_box"].setCurrentText(self.store.settings.get("quality", "best"))
        pref = self.store.settings.get("preferred_provider", "auto") or "auto"
        p["prov_box"].clear()
        p["prov_box"].addItem("Provider: Auto (Failover ON)", "auto")
        if pref.lower() != "auto":
            p["prov_box"].addItem(pref, pref)
            p["prov_box"].setCurrentIndex(1)

        cur_wl = self.store.get_watchlist_status(anime) or ""
        p["wl_box"].blockSignals(True)
        p["wl_box"].setCurrentIndex(max(0, p["wl_box"].findData(cur_wl)))
        p["wl_box"].blockSignals(False)
        p["pin_btn"].setIcon(svg_icon("pin", ORANGE if self.store.is_pinned(anime) else MUTED, 14))

        last_ep = self.store.get_last_episode(anime)
        if last_ep:
            rms = self.store.get_resume_pos(anime, last_ep)
            rtxt = f" ({rms // 60000}:{(rms // 1000) % 60:02d})" if rms > 10000 else ""
            p["play_main"].setText(f" Resume Ep {last_ep}{rtxt}")
        else:
            p["play_main"].setText(" Watch Ep 1")
        try:
            p["play_main"].clicked.disconnect()
        except Exception:
            pass
        p["play_main"].clicked.connect(lambda: self.play_episode(last_ep or (self.current_episodes[0].number if self.current_episodes else "1")))

        p["ep_loading"].setText("Loading episodes, titles & thumbnails...")
        p["ep_loading"].show()
        self._clear_ep_list()
        self.ep_chunk_box.blockSignals(True)
        self.ep_chunk_box.clear()
        self.ep_chunk_box.hide()
        self.ep_chunk_box.blockSignals(False)
        self._switch_page(6)

        self._begin_load()
        def _fetch():
            aid = self.client.resolve_id(anime)
            return self.client.get_episodes_rich(aid, anime.anilist_id)
        ew = Worker(_fetch)
        ew.signals.result.connect(self._on_episodes)
        ew.signals.error.connect(lambda e: (self._end_load(), p["ep_loading"].setText(f"Error: {e}")))
        self.pool.start(ew)

        # Fetch AniList related seasons if not already grouped
        if len(self.current_seasons) <= 1 and anime.anilist_id:
            rw = Worker(self.client.fetch_franchise_relations, anime.anilist_id)
            rw.signals.result.connect(self._on_relations)
            self.pool.start(rw)

    def _on_relations(self, rels: list[AnimeInfo]) -> None:
        if len(rels) > 1 and self.current_anime:
            seen = {s.anilist_id or s.id for s in self.current_seasons}
            for r in rels:
                k = r.anilist_id or r.id
                if k not in seen:
                    seen.add(k)
                    self.current_seasons.append(r)
            self._render_season_pills()

    def _render_season_pills(self) -> None:
        p = self.page_detail
        srow: QHBoxLayout = p["season_row"]
        clear_layout(srow)
        if len(self.current_seasons) <= 1:
            p["season_scroll"].hide()
            return
        cur_k = (self.current_anime.anilist_id or self.current_anime.id) if self.current_anime else ""
        tv_num = 0
        for s in self.current_seasons:
            sk = s.anilist_id or s.id
            if s.format == "TV":
                tv_num += 1
                prefix = f"S{tv_num}"
            elif s.format:
                prefix = s.format.replace("_", " ").title()
            else:
                prefix = "Entry"
            yr = f" · {s.season_year}" if s.season_year else ""
            ep_t = f" ({s.ep_count}ep)" if s.ep_count else ""
            b = QPushButton(f"{prefix}{yr}{ep_t}")
            b.setToolTip(s.title)
            b.setProperty("class", "chipBtn")
            b.setProperty("active", "true" if sk == cur_k else "false")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, target=s: self.open_detail(target, list(self.current_seasons)))
            srow.addWidget(b)
        srow.addStretch(1)
        p["season_scroll"].show()

    def _clear_ep_list(self) -> None:
        lay: QVBoxLayout = self.page_detail["ep_list_lay"]
        clear_layout(lay)

    def _on_episodes(self, eps: list[EpisodeInfo]) -> None:
        self._end_load()
        self.current_episodes = eps
        self.ep_chunk_box.blockSignals(True)
        self.ep_chunk_box.clear()
        chunk_size = 25
        if len(eps) > chunk_size:
            for start in range(0, len(eps), chunk_size):
                sub = eps[start : start + chunk_size]
                self.ep_chunk_box.addItem(f"Ep {sub[0].number} – {sub[-1].number}", start // chunk_size)
            # Jump automatically to the chunk containing the last watched episode!
            last = self.store.get_last_episode(self.current_anime) if self.current_anime else None
            if last:
                for i, e in enumerate(eps):
                    if e.number == last:
                        self.current_ep_chunk = i // chunk_size
                        break
            self.ep_chunk_box.setCurrentIndex(self.current_ep_chunk)
            self.ep_chunk_box.show()
        else:
            self.ep_chunk_box.hide()
        self.ep_chunk_box.blockSignals(False)
        self._render_episode_list()

    def _on_chunk_changed(self, idx: int) -> None:
        if idx >= 0:
            self.current_ep_chunk = idx
            self._render_episode_list()

    def _render_episode_list(self) -> None:
        self._clear_ep_list()
        p = self.page_detail
        if not self.current_episodes or not self.current_anime:
            p["ep_loading"].setText("No episodes released yet.")
            p["ep_loading"].show()
            return
        p["ep_loading"].hide()
        watched = self.store.get_watched_episodes(self.current_anime)
        self.ep_progress_lbl.setText(f"{len(watched)} / {len(self.current_episodes)} watched")

        q = self.ep_search.text().strip().lower()
        unwatched_only = self.ep_filter.currentIndex() == 1
        if q or unwatched_only:
            shown = [
                e for e in self.current_episodes
                if (not unwatched_only or e.number not in watched)
                and (not q or q in e.number.lower() or q in e.title.lower() or q in e.description.lower())
            ][:50]
            self.ep_chunk_box.setEnabled(False)
        else:
            self.ep_chunk_box.setEnabled(True)
            s = self.current_ep_chunk * 25
            shown = self.current_episodes[s : s + 25]

        lay: QVBoxLayout = p["ep_list_lay"]
        for ep in shown:
            row = EpisodeRow(ep, ep.number in watched, self.pool, self.store.settings)
            row.play_clicked.connect(self.play_episode)
            row.dl_clicked.connect(self.download_episode)
            row.watch_toggled.connect(lambda num: (self.store.toggle_episode_watched(self.current_anime, num), self._render_episode_list()))
            lay.addWidget(row)

    def _mark_all_watched(self) -> None:
        if self.current_anime and self.current_episodes:
            self.store.mark_all_watched(self.current_anime, [e.number for e in self.current_episodes])
            self._render_episode_list()
            self.show_toast("Marked all episodes as watched.")

    def _reset_progress(self) -> None:
        if self.current_anime:
            self.store.reset_progress(self.current_anime)
            self._render_episode_list()
            self.show_toast("Watch progress reset.")

    def _toggle_pin(self) -> None:
        if not self.current_anime:
            return
        if not self.store.is_in_watchlist(self.current_anime):
            self.store.set_watchlist_status(self.current_anime, "Plan to Watch")
            self.page_detail["wl_box"].blockSignals(True)
            self.page_detail["wl_box"].setCurrentIndex(max(0, self.page_detail["wl_box"].findData("Plan to Watch")))
            self.page_detail["wl_box"].blockSignals(False)
        pinned = self.store.toggle_pin(self.current_anime)
        self.page_detail["pin_btn"].setIcon(svg_icon("pin", ORANGE if pinned else MUTED, 14))
        self.show_toast("Pinned to top of Watchlist!" if pinned else "Unpinned.")

    def _copy_stream_url(self) -> None:
        if self.last_stream_url:
            QApplication.clipboard().setText(self.last_stream_url)
            self.show_toast("Stream URL copied!")
        else:
            self.show_toast("Play an episode first to copy its stream URL.")

    def _on_wl_changed(self) -> None:
        if self.current_anime:
            st = self.page_detail["wl_box"].currentData()
            self.store.set_watchlist_status(self.current_anime, st or None)
            self.show_toast(f"Watchlist: {st or 'Removed'}")

    def _check_schedule(self) -> None:
        if not self.current_anime:
            return
        self.air_lbl.setText("Checking...")
        w = Worker(self.client.get_next_episode_info, self.current_anime.title)
        w.signals.result.connect(lambda t: self.air_lbl.setText(t))
        w.signals.error.connect(lambda _: self.air_lbl.setText("Unavailable."))
        self.pool.start(w)

    def _load_providers_for_current(self) -> None:
        if not self.current_anime or not self.current_episodes:
            return
        ep = self.store.get_last_episode(self.current_anime) or self.current_episodes[0].number
        mode = self.page_detail["mode_box"].currentText()
        self._begin_load()
        w = Worker(lambda: self.client.get_streams(self.client.resolve_id(self.current_anime), ep, mode))
        w.signals.result.connect(self._on_providers_loaded)
        w.signals.error.connect(self._on_net_error)
        self.pool.start(w)

    def _on_providers_loaded(self, opts: list[StreamOption]) -> None:
        self._end_load()
        provs = self.client.available_providers(opts)
        pb: QComboBox = self.page_detail["prov_box"]
        pb.clear()
        pb.addItem("Provider: Auto (Failover ON)", "auto")
        for pr in provs:
            pb.addItem(pr, pr)
        self.show_toast(f"Loaded {len(provs)} provider/server option(s).")

    # ---- Built-in Native Player helpers ----
    def _close_player(self) -> None:
        self._on_player_fs(False)
        self.player_page.stop()
        self.backdrop.set_animated(bool(self.store.settings.get("sakura_bg", True)))
        self.stack.setCurrentIndex(6 if self.current_anime else 0)

    def _on_player_fs(self, on: bool) -> None:
        self._sidebar_ref.setVisible(not on)
        self._topbar_ref.setVisible(not on)
        if on:
            self.showFullScreen()
        else:
            self.showNormal()

    def _open_current_external(self) -> None:
        if self._last_chosen_stream and self.current_anime:
            launch_player(
                self._last_chosen_stream,
                f"{self.current_anime.title} - Episode {self._last_playing_ep}",
                self.store.settings.get("player_path"),
                self.store.settings.get("player_flags", ""),
            )
            self.show_toast("Opened in external player.")
        else:
            self.show_toast("No active stream to open externally.")

    def _step_episode(self, delta: int) -> None:
        if not self.current_episodes or not self._last_playing_ep:
            return
        nums = [e.number for e in self.current_episodes]
        if self._last_playing_ep in nums:
            i = nums.index(self._last_playing_ep) + delta
            if 0 <= i < len(nums):
                self.play_episode(nums[i])

    def _save_resume_ms(self, ms: int) -> None:
        if self.current_anime and self._last_playing_ep:
            self.store.save_resume_pos(self.current_anime, self._last_playing_ep, ms)

    def _play_local_native(self, path: str) -> None:
        self._last_chosen_stream = None
        self.stack.setCurrentIndex(7)
        self.player_page.load_local(path, Path(path).stem)
        self.player_page.setFocus()

    def _switch_next_provider(self) -> None:
        if not self._last_stream_options or not self.current_anime:
            self.show_toast("No alternate providers loaded.")
            return
        seen: list[StreamOption] = []
        seen_keys: set[tuple[str, str]] = set()
        for o in self._last_stream_options:
            k = (o.provider, o.server)
            if k not in seen_keys:
                seen_keys.add(k)
                seen.append(o)
        if len(seen) <= 1:
            self.show_toast("No other provider available for this episode.")
            return
        cur_k = (self._last_chosen_stream.provider, self._last_chosen_stream.server) if self._last_chosen_stream else None
        cur_i = next((i for i, o in enumerate(seen) if (o.provider, o.server) == cur_k), -1)
        nxt = seen[(cur_i + 1) % len(seen)]
        self._last_chosen_stream = nxt
        ep_title = next((f" — {e.title}" for e in self.current_episodes if e.number == self._last_playing_ep and e.title), "")
        self.player_page.load_stream(
            nxt.url,
            f"{self.current_anime.title} · Ep {self._last_playing_ep}{ep_title}",
            referer=nxt.referer,
            origin=nxt.origin,
            sub_url=nxt.sub_url,
        )
        cc_txt = "CC available" if nxt.sub_url else "No external CC"
        self.show_toast(f"Switched to {nxt.provider}/{nxt.server} ({nxt.quality} · {cc_txt})")

    # ---- Playback w/ Built-in Native Player & Auto-Failover ----
    def play_episode(self, ep: str) -> None:
        if not self.current_anime:
            return
        anime = self.current_anime
        mode = self.page_detail["mode_box"].currentText()
        quality = self.page_detail["q_box"].currentText()
        provider = self.page_detail["prov_box"].currentData() or "auto"
        self._begin_load()
        self.show_toast(f"Finding working {mode.upper()} stream for Ep {ep}...")

        def _work():
            aid = self.client.resolve_id(anime)
            opts = self.client.get_streams(aid, ep, mode)
            chosen, failed = self.client.pick_working_stream(opts, quality, provider)
            return chosen, opts, failed

        def _ok(res):
            chosen, opts, failed = res
            self._end_load()
            self._last_stream_options = opts
            self._last_chosen_stream = chosen
            self._last_playing_ep = ep
            self.last_stream_url = chosen.url
            self.store.mark_watched(anime, ep, mode)
            self._render_episode_list()
            ep_title = next((f" — {e.title}" for e in self.current_episodes if e.number == ep and e.title), "")
            start_ms = self.store.get_resume_pos(anime, ep)
            self.stack.setCurrentIndex(7)
            self.backdrop.set_animated(False)
            self.player_page.load_stream(
                chosen.url,
                f"{anime.title} · Ep {ep}{ep_title}",
                referer=chosen.referer,
                origin=chosen.origin,
                sub_url=chosen.sub_url,
                start_ms=start_ms,
            )
            self.player_page.setFocus()
            cc_txt = "CC available" if chosen.sub_url else "No external CC"
            if failed:
                self.show_toast(f"Switched to {chosen.provider}/{chosen.server} ({cc_txt}; skipped {len(failed)} blocked).", ms=5500)
            else:
                self.show_toast(f"Playing Ep {ep} ({chosen.provider}/{chosen.server} · {cc_txt})", ms=4000)

        w = Worker(_work)
        w.signals.result.connect(_ok)
        w.signals.error.connect(self._on_net_error)
        self.pool.start(w)

    # ---- Downloads w/ Auto-Failover & Fast Multi-Thread HLS ----
    def download_episode(self, ep: str, anime_override: Optional[AnimeInfo] = None, mode_override: Optional[str] = None, quality_override: Optional[str] = None, prov_override: Optional[str] = None) -> None:
        anime = anime_override or self.current_anime
        if not anime:
            return
        mode = mode_override or self.page_detail["mode_box"].currentText()
        quality = quality_override or self.page_detail["q_box"].currentText()
        provider = prov_override or self.page_detail["prov_box"].currentData() or "auto"
        out_dir = Path(self.store.settings.get("download_dir", str(Path.home() / "Videos" / "KitsuneTube")))
        cancel = threading.Event()
        pause = threading.Event()
        payload = {"anime": anime, "ep": ep, "mode": mode, "quality": quality, "provider": provider}
        row = ActiveDownloadRow(anime.title, ep, mode, cancel, pause, payload)
        row.retry_clicked.connect(lambda d: self.download_episode(d["ep"], d["anime"], d["mode"], d["quality"], d["provider"]))
        self.page_downloads["hint"].hide()
        self.page_downloads["active_header"].show()
        self.page_downloads["active_box"].insertWidget(0, row)

        sig = WorkerSignals()
        sig.progress.connect(row.set_progress)
        sig.error.connect(row.set_failed)
        def _done(res):
            vp, sp, prov = res
            row.deleteLater()
            self.store.add_download(anime.title, ep, mode, vp, sp, prov, anime.cover_url, anime.to_dict())
            self._render_downloads()
            if self.page_downloads["active_box"].count() <= 1:
                self.page_downloads["active_header"].hide()
            self.show_toast(f"Downloaded {anime.title} Ep {ep} ({prov})")
        sig.result.connect(_done)

        proxy = (self.store.settings.get("proxy_url") or "").strip()
        verify = bool(self.store.settings.get("verify_ssl", True))
        dl_threads = int(self.store.settings.get("dl_threads", 20))
        client = self.client

        class _DlTask(QRunnable):
            def run(self) -> None:
                try:
                    aid = client.resolve_id(anime)
                    opts = client.get_streams(aid, ep, mode)
                    candidates = client._ordered_candidates(opts, quality, provider)
                    last_err = None
                    tried: set[tuple[str, str]] = set()
                    for cand in candidates:
                        sk = (cand.provider, cand.server)
                        if sk in tried:
                            continue
                        tried.add(sk)
                        if cancel.is_set():
                            raise RuntimeError("Download cancelled.")
                        try:
                            sig.progress.emit(0.0, f"Trying {cand.provider}/{cand.server}...")
                            name = f"{anime.title} - Ep {ep} [{mode.upper()}]"
                            vp, sp = download_stream(
                                cand, out_dir / sanitize_filename(anime.title), name,
                                progress_cb=lambda f, txt, pr=cand.provider: sig.progress.emit(f, f"{pr} · {txt}"),
                                cancel_event=cancel, pause_event=pause, proxy=proxy, verify_ssl=verify, max_workers=dl_threads,
                            )
                            sig.result.emit((vp, sp, cand.provider))
                            return
                        except Exception as exc:
                            last_err = exc
                            if "cancelled" in str(exc).lower():
                                raise
                            continue
                    raise RuntimeError(f"All providers failed: {last_err}")
                except Exception as exc:
                    sig.error.emit(str(exc))

        self.pool.start(_DlTask())

    def _download_range_dialog(self) -> None:
        if not self.current_episodes:
            return
        avail = [e.number for e in self.current_episodes]
        text, ok = QInputDialog.getText(self, "Batch Download", f"Range (e.g. 1-6, 1,3,5, all, unwatched).\nAvailable: {avail[0]}–{avail[-1]}")
        if not ok or not text.strip():
            return
        raw = text.strip().lower()
        if raw == "all":
            eps = avail
        elif raw == "unwatched":
            w = self.store.get_watched_episodes(self.current_anime) if self.current_anime else set()
            eps = [e for e in avail if e not in w]
        else:
            eps = parse_episode_range(raw, avail)
        if not eps:
            self.show_toast("No matching episodes.", is_error=True)
            return
        for ep in eps:
            self.download_episode(ep)
        self.show_toast(f"Queued {len(eps)} episode(s) with auto-failover.")
        self.navigate("downloads")

    # ---- Settings ----
    def _save_settings(self) -> None:
        st = self.store.settings
        st["mode"] = self.set_mode.currentText()
        st["quality"] = self.set_quality.currentText()
        st["preferred_provider"] = self.set_provider.text().strip() or "auto"
        st["grid_density"] = self.set_density.currentText()
        st["dl_threads"] = int(self.set_dl_threads.currentData() or 20)
        st["sakura_bg"] = self.set_sakura.isChecked()
        self.backdrop.set_animated(st["sakura_bg"])
        st["download_dir"] = self.set_dl.text().strip()
        st["player_path"] = self.set_player.text().strip()
        st["player_flags"] = self.set_pflags.text().strip()
        st["mirror_url"] = self.set_mirror.text().strip() or DEFAULT_MIRURO_BASE
        st["proxy_url"] = self.set_proxy.text().strip()
        st["use_doh"] = self.set_doh.isChecked()
        st["verify_ssl"] = self.set_verify.isChecked()
        self.store.save()
        self.client.update_settings(st)
        reset_image_session(st["proxy_url"], st["verify_ssl"])

    def _run_diagnostics(self) -> None:
        self.diag_out.setText("Running checks...")
        self._begin_load()
        w = Worker(self.client.diagnostics)
        w.signals.result.connect(self._on_diag)
        w.signals.error.connect(lambda e: (self._end_load(), self.diag_out.setText(f"Error: {e}")))
        self.pool.start(w)

    def _on_diag(self, d: dict) -> None:
        self._end_load()
        doh = ", ".join(d["doh_ips"][:2]) if d["doh_ips"] else "n/a"
        self.diag_out.setText(
            f"Truststore: {'ON' if d['truststore'] else 'OFF'}  |  DNS: {d['dns_ip']}  |  "
            f"DoH: {doh}  |  Miruro: {d['miruro_status']}  |  Images: {'OK' if d['anilist_ok'] else 'BLOCKED'}"
        )

    def _browse_dl_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose Download Folder", self.set_dl.text())
        if d:
            self.set_dl.setText(d)
            self._save_settings()

    def _browse_player(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Select Video Player (.exe)", "", "Executables (*.exe)")
        if f:
            self.set_player.setText(f)
            self._save_settings()

    def _export_backup(self) -> None:
        f, _ = QFileDialog.getSaveFileName(self, "Export KitsuneTube Library", "kitsunetube-backup.json", "JSON (*.json)")
        if f:
            self.store.export_backup(Path(f))
            self.show_toast("Backup exported.")

    def _import_backup(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Import KitsuneTube Library", "", "JSON (*.json)")
        if f:
            self.store.import_backup(Path(f))
            self.show_toast("Backup imported.")

    def _clear_history(self) -> None:
        if QMessageBox.question(self, "Clear History", "Clear all watch history?") == QMessageBox.Yes:
            self.store.data["history"] = []
            self.store.save()
            self.show_toast("History cleared.")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        idx = self.stack.currentIndex() if hasattr(self, "stack") else -1
        if idx == 0 and getattr(self, "discover_items", None):
            self._populate_grid(self.page_discover, [(a, "", False) for a in self.discover_items], "No anime found.")
        elif idx == 1 and getattr(self, "search_items", None):
            self._apply_local_search_filter(self.page_search["lfilter"].text())

    def closeEvent(self, event) -> None:
        self.store.settings["win_w"] = self.width()
        self.store.settings["win_h"] = self.height()
        self.store.save()
        super().closeEvent(event)


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("KitsuneTube")
    load_bundled_fonts()
    app.setStyleSheet(build_qss())
    win = KitsuneTubeWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
