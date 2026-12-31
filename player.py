"""Built-in native video player for KitsuneTube (QtMultimedia + proven live MPEG-TS HLS streamer + seeking + VTT subtitles)."""
from __future__ import annotations

import http.server
import re
import socketserver
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import requests
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from icons import svg_icon

ORANGE = "#F47521"
ORANGE_LIGHT = "#FFA14E"
SAKURA = "#FF99B8"
TEXT = "#F8F6FC"
MUTED = "#A7A2BA"
BORDER = "rgba(255, 194, 212, 38)"


# ---------------------------------------------------------------------------
# Lightweight VTT subtitle parser
# ---------------------------------------------------------------------------

def _ts_to_ms(ts: str) -> int:
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    try:
        if len(parts) == 3:
            h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
        else:
            h, m, s = 0, int(parts[0]), float(parts[1])
        return int((h * 3600 + m * 60 + s) * 1000)
    except Exception:
        return 0


def parse_vtt(text: str) -> list[tuple[int, int, str]]:
    cues: list[tuple[int, int, str]] = []
    for blk in re.split(r"\r?\n\r?\n+", text.strip()):
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        ts_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if ts_idx == -1:
            continue
        left, right = lines[ts_idx].split("-->", 1)
        start_ms = _ts_to_ms(left)
        end_ms = _ts_to_ms(right.split()[0])
        body = re.sub(r"<[^>]+>", "", " ".join(lines[ts_idx + 1 :])).strip()
        if body and end_ms > start_ms:
            cues.append((start_ms, end_ms, body))
    return cues


# ---------------------------------------------------------------------------
# Proven MPEG-TS Live Streamer (fixes Qt 6.11 Windows Error.FormatError on .m3u8!)
# ---------------------------------------------------------------------------

class _StreamSession:
    def __init__(self, segs: list[tuple[str, Optional[bytes], int]], headers: dict[str, str]):
        self.segs = segs  # [(url, aes_key_or_none, media_seq)]
        self.headers = headers
        self.cancelled = False


_SESSIONS: dict[str, _StreamSession] = {}
_SERVER: Optional[socketserver.ThreadingTCPServer] = None
_PORT: int = 0
_LOCK = threading.Lock()
_TLS = threading.local()


def _http_sess() -> requests.Session:
    s = getattr(_TLS, "sess", None)
    if s is None:
        s = requests.Session()
        _TLS.sess = s
    return s


def _decrypt_aes128(data: bytes, key: bytes, seq: int) -> bytes:
    from Crypto.Cipher import AES
    return AES.new(key, AES.MODE_CBC, seq.to_bytes(16, "big")).decrypt(data)


class _TSHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        return

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/live.ts":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        qs = urllib.parse.parse_qs(parsed.query)
        sid = qs.get("sid", [""])[0]
        start_idx = int(qs.get("start", ["0"])[0] or "0")
        st = _SESSIONS.get(sid)
        if not st or not st.segs:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start_idx = max(0, min(len(st.segs) - 1, start_idx))
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        sess = _http_sess()
        # Prefetch 2 segments ahead for silky-smooth buffering!
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs: dict[int, object] = {}

            def _fetch(idx: int) -> bytes:
                u, key, seq = st.segs[idx]
                for attempt in range(2):
                    try:
                        r = sess.get(u, headers=st.headers, timeout=15)
                        if r.status_code == 200 and r.content:
                            raw = r.content
                            if key:
                                raw = _decrypt_aes128(raw, key, seq)
                            return raw
                    except Exception:
                        if attempt == 0:
                            time.sleep(0.25)
                return b""

            for idx in range(start_idx, len(st.segs)):
                if st.cancelled:
                    break
                # Queue current + next 2 segments
                for ahead in range(idx, min(idx + 3, len(st.segs))):
                    if ahead not in futs:
                        futs[ahead] = pool.submit(_fetch, ahead)
                data = futs.pop(idx).result()
                if not data:
                    continue
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except Exception:
                    break


def _ensure_server() -> int:
    global _SERVER, _PORT
    with _LOCK:
        if _SERVER is None:
            _SERVER = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _TSHandler)
            _SERVER.daemon_threads = True
            _PORT = _SERVER.server_address[1]
            threading.Thread(target=_SERVER.serve_forever, daemon=True).start()
    return _PORT


def _load_hls_segments(url: str, headers: dict[str, str]) -> tuple[list[tuple[str, Optional[bytes], int]], list[int]]:
    """Fetch HLS media playlist and return (segments, cumulative_start_ms)."""
    sess = _http_sess()
    text = sess.get(url, headers=headers, timeout=10).text
    lines = [ln.strip() for ln in text.replace("\r", "").splitlines() if ln.strip()]
    base = url
    # Descend into first variant if given a master playlist
    if any(ln.startswith("#EXT-X-STREAM-INF:") for ln in lines):
        for i, ln in enumerate(lines):
            if ln.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines):
                base = urllib.parse.urljoin(url, lines[i + 1])
                text = sess.get(base, headers=headers, timeout=10).text
                lines = [l.strip() for l in text.replace("\r", "").splitlines() if l.strip()]
                break

    segs: list[tuple[str, Optional[bytes], int]] = []
    cum_ms: list[int] = []
    cur_ms = 0
    pending_dur = 4000
    cur_key: Optional[bytes] = None
    key_cache: dict[str, bytes] = {}
    seq = 0
    mseq = re.search(r"#EXT-X-MEDIA-SEQUENCE:(\d+)", text)
    if mseq:
        seq = int(mseq.group(1))

    for ln in lines:
        if ln.startswith("#EXT-X-KEY:"):
            if "METHOD=AES-128" in ln:
                um = re.search(r'URI="([^"]+)"', ln)
                if um:
                    kurl = urllib.parse.urljoin(base, um.group(1))
                    if kurl not in key_cache:
                        key_cache[kurl] = sess.get(kurl, headers=headers, timeout=10).content
                    cur_key = key_cache[kurl]
            elif "METHOD=NONE" in ln:
                cur_key = None
        elif ln.startswith("#EXTINF:"):
            dm = re.search(r"#EXTINF:([\d.]+)", ln)
            if dm:
                pending_dur = int(float(dm.group(1)) * 1000)
        elif not ln.startswith("#"):
            segs.append((urllib.parse.urljoin(base, ln), cur_key, seq))
            cum_ms.append(cur_ms)
            cur_ms += pending_dur
            seq += 1
    cum_ms.append(cur_ms)  # total duration at index len(segs)
    return segs, cum_ms


# ---------------------------------------------------------------------------
# Built-in Player Widget
# ---------------------------------------------------------------------------

def _fmt_ms(ms: int) -> str:
    s = max(0, ms // 1000)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


class _DblClickVideoWidget(QVideoWidget):
    double_clicked = Signal()

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class NativePlayerWidget(QWidget):
    back_requested = Signal()
    prev_requested = Signal()
    next_requested = Signal()
    next_provider_requested = Signal()
    external_requested = Signal()
    fullscreen_toggled = Signal(bool)
    progress_saved = Signal(int)  # emits current position_ms for resume

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._cues: list[tuple[int, int, str]] = []
        self._subs_on = True
        self._seeking = False
        self._is_fs = False
        self._is_hls = False
        self._sid = ""
        self._cum_ms: list[int] = []
        self._total_ms: int = 0
        self._offset_ms: int = 0
        self._last_saved_s: int = -1

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.85)
        self.player.setAudioOutput(self.audio)

        self._build_ui()
        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(self._on_dur)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.errorOccurred.connect(self._on_err)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        self.back_btn = QPushButton(" Back")
        self.back_btn.setObjectName("secondaryBtn")
        self.back_btn.setIcon(svg_icon("arrow_left", TEXT, 14))
        self.back_btn.clicked.connect(self._on_back)
        hdr.addWidget(self.back_btn)

        self.title_lbl = QLabel("KitsuneTube Player")
        self.title_lbl.setStyleSheet(f"background: transparent; color: {TEXT}; font-size: 16px; font-weight: 800;")
        hdr.addWidget(self.title_lbl, 1)

        self.ext_btn = QPushButton(" External Player")
        self.ext_btn.setObjectName("secondaryBtn")
        self.ext_btn.setIcon(svg_icon("external", ORANGE, 13))
        self.ext_btn.setToolTip("Open stream in mpv/VLC instead")
        self.ext_btn.clicked.connect(self.external_requested.emit)
        hdr.addWidget(self.ext_btn)
        root.addLayout(hdr)

        self.stage = QFrame()
        self.stage.setObjectName("playerStage")
        self.stage.setStyleSheet("QFrame#playerStage { background: #05040A; border: 1px solid " + BORDER + "; border-radius: 14px; }")
        self.stage.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        sl = QVBoxLayout(self.stage)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(0)

        self.video = _DblClickVideoWidget()
        self.video.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.video.double_clicked.connect(self.toggle_fullscreen)
        self.player.setVideoOutput(self.video)
        sl.addWidget(self.video, 1)

        self.sub_lbl = QLabel("")
        self.sub_lbl.setAlignment(Qt.AlignCenter)
        self.sub_lbl.setWordWrap(True)
        self.sub_lbl.setFixedHeight(60)
        self.sub_lbl.setStyleSheet(
            "background: rgba(8, 6, 14, 215); color: #FFFFFF; font-size: 16.5px; "
            "font-weight: 700; padding: 6px 24px; border-bottom-left-radius: 13px; border-bottom-right-radius: 13px;"
        )
        # Keep always visible so the video NEVER jumps/resizes when captions appear or disappear!
        sl.addWidget(self.sub_lbl)
        root.addWidget(self.stage, 1)

        deck = QFrame()
        deck.setObjectName("playerDeck")
        deck.setStyleSheet("QFrame#playerDeck { background: rgba(18, 15, 30, 236); border: 1px solid " + BORDER + "; border-radius: 12px; }")
        dl = QVBoxLayout(deck)
        dl.setContentsMargins(14, 10, 14, 10)
        dl.setSpacing(6)

        sr = QHBoxLayout()
        self.time_cur = QLabel("00:00")
        self.time_cur.setStyleSheet(f"background: transparent; color: {TEXT}; font-size: 11.5px; font-weight: 700;")
        sr.addWidget(self.time_cur)

        self.seek = QSlider(Qt.Horizontal)
        self.seek.setRange(0, 1000)
        self.seek.setStyleSheet(f"""
            QSlider::groove:horizontal {{ background: rgba(255,255,255,40); height: 6px; border-radius: 3px; }}
            QSlider::sub-page:horizontal {{ background: {ORANGE}; border-radius: 3px; }}
            QSlider::handle:horizontal {{ background: {ORANGE_LIGHT}; width: 14px; height: 14px; margin: -4px 0; border-radius: 7px; }}
        """)
        self.seek.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek.sliderReleased.connect(self._on_seek_release)
        sr.addWidget(self.seek, 1)

        self.time_tot = QLabel("00:00")
        self.time_tot.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11.5px; font-weight: 700;")
        sr.addWidget(self.time_tot)
        dl.addLayout(sr)

        br = QHBoxLayout()
        br.setSpacing(7)
        self.prev_btn = QPushButton(" Prev")
        self.prev_btn.setObjectName("secondaryBtn")
        self.prev_btn.setIcon(svg_icon("arrow_left", TEXT, 13))
        self.prev_btn.clicked.connect(self.prev_requested.emit)
        br.addWidget(self.prev_btn)

        self.rew_btn = QPushButton("-10s")
        self.rew_btn.setObjectName("secondaryBtn")
        self.rew_btn.clicked.connect(lambda: self.seek_rel(-10000))
        br.addWidget(self.rew_btn)

        self.play_btn = QPushButton(" Pause")
        self.play_btn.setObjectName("primaryBtn")
        self.play_btn.setIcon(svg_icon("pause", "#120B08", 14))
        self.play_btn.setMinimumWidth(96)
        self.play_btn.clicked.connect(self.toggle_play)
        br.addWidget(self.play_btn)

        self.fwd_btn = QPushButton("+10s")
        self.fwd_btn.setObjectName("secondaryBtn")
        self.fwd_btn.clicked.connect(lambda: self.seek_rel(10000))
        br.addWidget(self.fwd_btn)

        self.skip_op_btn = QPushButton("Skip +85s")
        self.skip_op_btn.setObjectName("secondaryBtn")
        self.skip_op_btn.setToolTip("Skip anime opening (+85 seconds)")
        self.skip_op_btn.clicked.connect(lambda: self.seek_rel(85000))
        br.addWidget(self.skip_op_btn)

        self.next_btn = QPushButton(" Next")
        self.next_btn.setObjectName("secondaryBtn")
        self.next_btn.setIcon(svg_icon("skip_forward", ORANGE, 13))
        self.next_btn.clicked.connect(self.next_requested.emit)
        br.addWidget(self.next_btn)

        br.addStretch(1)

        self.speed_box = QComboBox()
        self.speed_box.setFixedWidth(74)
        for sp in ("0.75x", "1.0x", "1.25x", "1.5x", "2.0x"):
            self.speed_box.addItem(sp, float(sp[:-1]))
        self.speed_box.setCurrentIndex(1)
        self.speed_box.currentIndexChanged.connect(lambda: self.player.setPlaybackRate(float(self.speed_box.currentData() or 1.0)))
        br.addWidget(self.speed_box)

        self.cc_badge = QLabel("CC: --")
        self.cc_badge.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11px; font-weight: 700; padding-right: 3px;")
        br.addWidget(self.cc_badge)

        self.cc_btn = QPushButton("CC")
        self.cc_btn.setObjectName("secondaryBtn")
        self.cc_btn.setCheckable(True)
        self.cc_btn.setChecked(True)
        self.cc_btn.clicked.connect(self._toggle_cc)
        br.addWidget(self.cc_btn)

        self.sw_prov_btn = QPushButton("Switch Src")
        self.sw_prov_btn.setObjectName("secondaryBtn")
        self.sw_prov_btn.setToolTip("Try next provider/server if this stream buffers or fails")
        self.sw_prov_btn.clicked.connect(self.next_provider_requested.emit)
        br.addWidget(self.sw_prov_btn)

        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(85)
        self.vol.setFixedWidth(84)
        self.vol.setToolTip("Volume")
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100.0))
        br.addWidget(self.vol)

        self.fs_btn = QPushButton(" Full")
        self.fs_btn.setObjectName("secondaryBtn")
        self.fs_btn.setIcon(svg_icon("external", TEXT, 13))
        self.fs_btn.clicked.connect(self.toggle_fullscreen)
        br.addWidget(self.fs_btn)
        dl.addLayout(br)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet(f"background: transparent; color: {SAKURA}; font-size: 11px;")
        self.status_lbl.hide()
        dl.addWidget(self.status_lbl)
        root.addWidget(deck)

    def _cancel_old_session(self) -> None:
        if self._sid and self._sid in _SESSIONS:
            _SESSIONS[self._sid].cancelled = True
            _SESSIONS.pop(self._sid, None)
        self._sid = ""

    def load_stream(self, url: str, title: str, referer: str = "", origin: str = "", sub_url: str = "", start_ms: int = 0) -> None:
        self._cancel_old_session()
        self.title_lbl.setText(title)
        self._cues = []
        self._offset_ms = 0
        self._total_ms = 0
        self._last_saved_s = -1
        self.sub_lbl.setText("")
        self.status_lbl.setText("Loading stream...")
        self.status_lbl.show()
        self.time_cur.setText("00:00")
        self.time_tot.setText("00:00")
        self.seek.setValue(0)

        hdrs = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        if referer:
            hdrs["Referer"] = referer
        if origin:
            hdrs["Origin"] = origin

        if sub_url:
            self.cc_badge.setText("CC: Loading...")
            self.cc_badge.setStyleSheet(f"background: transparent; color: {ORANGE_LIGHT}; font-size: 11px; font-weight: 700; padding-right: 3px;")
            threading.Thread(target=self._fetch_subs, args=(sub_url, referer, origin), daemon=True).start()
        else:
            self.cc_badge.setText("CC: None")
            self.cc_badge.setStyleSheet(f"background: transparent; color: {MUTED}; font-size: 11px; font-weight: 700; padding-right: 3px;")

        if ".m3u8" in url.lower():
            self._is_hls = True
            self.player.stop()
            # Load HLS playlist off the UI thread so GUI never freezes
            def _prep() -> None:
                try:
                    segs, cum_ms = _load_hls_segments(url, hdrs)
                    if not segs:
                        raise RuntimeError("Empty HLS playlist.")
                    port = _ensure_server()
                    sid = str(int(time.time() * 1000))
                    _SESSIONS[sid] = _StreamSession(segs, hdrs)
                    self._sid = sid
                    self._cum_ms = cum_ms
                    self._total_ms = cum_ms[-1] if cum_ms else 0
                    self.time_tot.setText(_fmt_ms(self._total_ms))
                    self._start_hls_at(start_ms, port)
                except Exception as exc:
                    self.status_lbl.setText(f"Stream load failed: {exc}")
                    self.status_lbl.show()
            threading.Thread(target=_prep, daemon=True).start()
        else:
            self._is_hls = False
            self.player.setSource(QUrl(url))
            self.player.play()

    def _start_hls_at(self, target_ms: int, port: Optional[int] = None) -> None:
        if not self._sid or not self._cum_ms:
            return
        port = port or _PORT
        target_ms = max(0, min(self._total_ms - 1000, target_ms))
        seg_idx = 0
        for i, ms in enumerate(self._cum_ms[:-1]):
            if ms <= target_ms:
                seg_idx = i
            else:
                break
        self._offset_ms = self._cum_ms[seg_idx]
        self.player.setSource(QUrl(f"http://127.0.0.1:{port}/live.ts?sid={self._sid}&start={seg_idx}"))
        self.player.play()

    def load_local(self, file_path: str, title: str = "", sub_path: str = "") -> None:
        self._cancel_old_session()
        self._is_hls = False
        self._offset_ms = 0
        self._total_ms = 0
        p = Path(file_path)
        self.title_lbl.setText(title or p.stem)
        self._cues = []
        self.sub_lbl.setText("")
        self.status_lbl.hide()
        self.player.setSource(QUrl.fromLocalFile(str(p)))
        self.player.play()
        sp = Path(sub_path) if sub_path else p.with_suffix(".vtt")
        if sp.exists():
            try:
                self._cues = parse_vtt(sp.read_text(encoding="utf-8", errors="ignore"))
                self.cc_badge.setText(f"CC: Ready ({len(self._cues)})")
                self.cc_badge.setStyleSheet("background: transparent; color: #39D282; font-size: 11px; font-weight: 700; padding-right: 3px;")
            except Exception:
                pass
        else:
            self.cc_badge.setText("CC: None")

    def _fetch_subs(self, sub_url: str, referer: str, origin: str) -> None:
        try:
            hdrs = {"User-Agent": "Mozilla/5.0"}
            if referer:
                hdrs["Referer"] = referer
            if origin:
                hdrs["Origin"] = origin
            r = requests.get(sub_url, headers=hdrs, timeout=12)
            if r.status_code == 200 and r.text:
                cues = parse_vtt(r.text)
                self._cues = cues
                if cues:
                    self.cc_badge.setText(f"CC: Ready ({len(cues)})")
                    self.cc_badge.setStyleSheet("background: transparent; color: #39D282; font-size: 11px; font-weight: 700; padding-right: 3px;")
                    return
        except Exception:
            pass
        self.cc_badge.setText("CC: Failed")
        self.cc_badge.setStyleSheet("background: transparent; color: #FF5C6C; font-size: 11px; font-weight: 700; padding-right: 3px;")

    def stop(self) -> None:
        self._cancel_old_session()
        self.player.stop()

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def seek_rel(self, delta_ms: int) -> None:
        cur = self._offset_ms + self.player.position()
        if self._is_hls and self._total_ms > 0:
            self._start_hls_at(cur + delta_ms)
        else:
            self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + delta_ms)))

    def toggle_fullscreen(self) -> None:
        self._is_fs = not self._is_fs
        self.fullscreen_toggled.emit(self._is_fs)

    def _toggle_cc(self) -> None:
        self._subs_on = self.cc_btn.isChecked()
        if not self._subs_on:
            self.sub_lbl.setText("")

    def _on_back(self) -> None:
        if self._is_fs:
            self.toggle_fullscreen()
        self.stop()
        self.back_requested.emit()

    def _on_seek_release(self) -> None:
        self._seeking = False
        frac = self.seek.value() / 1000.0
        if self._is_hls and self._total_ms > 0:
            self._start_hls_at(int(self._total_ms * frac))
        else:
            dur = self.player.duration()
            if dur > 0:
                self.player.setPosition(int(dur * frac))

    def _on_pos(self, ms: int) -> None:
        real_ms = (self._offset_ms + ms) if self._is_hls else ms
        self.time_cur.setText(_fmt_ms(real_ms))
        dur = self._total_ms if (self._is_hls and self._total_ms > 0) else self.player.duration()
        if not self._seeking and dur > 0:
            self.seek.setValue(int(min(1.0, real_ms / dur) * 1000))
        if self.status_lbl.isVisible() and ms > 150:
            self.status_lbl.hide()
        # Emit resume timestamp every 5 seconds
        sec = real_ms // 1000
        if sec > 5 and sec // 5 != self._last_saved_s:
            self._last_saved_s = sec // 5
            self.progress_saved.emit(real_ms)
        if self._subs_on and self._cues:
            txt = ""
            for s, e, b in self._cues:
                if s <= real_ms <= e:
                    txt = b
                    break
            if self.sub_lbl.text() != txt:
                self.sub_lbl.setText(txt)

    def _on_dur(self, dur: int) -> None:
        if not self._is_hls and dur > 0:
            self.time_tot.setText(_fmt_ms(dur))

    def _on_state(self, st) -> None:
        playing = st == QMediaPlayer.PlayingState
        self.play_btn.setText(" Pause" if playing else " Play")
        self.play_btn.setIcon(svg_icon("pause" if playing else "play", "#120B08", 14))

    def _on_media_status(self, status) -> None:
        if status == QMediaPlayer.LoadingMedia:
            self.status_lbl.setText("Connecting to stream...")
            self.status_lbl.show()
        elif status == QMediaPlayer.BufferingMedia:
            self.status_lbl.setText("Buffering...")
            self.status_lbl.show()
        elif status in (QMediaPlayer.BufferedMedia, QMediaPlayer.LoadedMedia):
            self.status_lbl.hide()
        elif status == QMediaPlayer.InvalidMedia:
            self.status_lbl.setText("Stream error — click 'Switch Src' or 'External Player'.")
            self.status_lbl.show()
        elif status == QMediaPlayer.EndOfMedia:
            self.next_requested.emit()

    def _on_err(self, _err, msg: str) -> None:
        self.status_lbl.setText(f"Player error: {msg} — try 'Switch Src' or 'External Player'.")
        self.status_lbl.show()

    def keyPressEvent(self, event) -> None:
        k = event.key()
        if k == Qt.Key_Space:
            self.toggle_play()
        elif k == Qt.Key_Left:
            self.seek_rel(-10000)
        elif k == Qt.Key_Right:
            self.seek_rel(10000)
        elif k == Qt.Key_Up:
            self.vol.setValue(min(100, self.vol.value() + 5))
        elif k == Qt.Key_Down:
            self.vol.setValue(max(0, self.vol.value() - 5))
        elif k == Qt.Key_F:
            self.toggle_fullscreen()
        elif k == Qt.Key_M:
            self.audio.setMuted(not self.audio.isMuted())
        elif k == Qt.Key_Escape:
            self._on_back()
        else:
            super().keyPressEvent(event)
