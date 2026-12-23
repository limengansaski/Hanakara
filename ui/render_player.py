"""实时渲染播放器：视频 + libass 实时出帧 + 音频时钟 + 可跳转进度条。"""
from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QFont, QImage, QKeySequence, QPainter,
                           QPainterPath, QShortcut)
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

try:  # 无 QtMultimedia 时静音播放，画面仍可用
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    HAS_MEDIA = True
except Exception:  # noqa: BLE001
    QAudioOutput = QMediaPlayer = None  # type: ignore
    HAS_MEDIA = False

from core import audio, preview, projects
from core import template as template_core

from .timing_page import ToolIconButton

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

SEEK_DEBOUNCE_MS = 35


def _fmt(ms: int) -> str:
    ms = max(0, int(ms))
    sec = ms / 1000.0
    if sec >= 3600:
        return f"{int(sec // 3600)}:{int(sec % 3600 // 60):02d}:{sec % 60:05.2f}"
    return f"{int(sec // 60)}:{sec % 60:05.2f}"


# ---------------------------------------------------------------- 画面
class VideoCanvas(QWidget):
    """黑底视频画布：等比居中、圆角裁剪、无画面时显示提示。"""

    clicked = Signal()
    doubleClicked = Signal()

    def __init__(self):
        super().__init__()
        self._image: QImage | None = None
        self._hint = ""
        self._notice = ""
        self._badge = ""
        self.setMinimumSize(380, 214)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)

    def set_image(self, image: QImage | None) -> None:
        self._image = image
        if image is not None:
            self._hint = ""
            self._notice = ""
        self.update()

    def set_hint(self, text: str) -> None:
        self._image = None
        self._notice = ""
        self._hint = text
        self.update()

    def set_notice(self, text: str) -> None:
        self._notice = text
        self.update()

    def set_badge(self, text: str) -> None:
        self._badge = text
        self.update()

    def image(self) -> QImage | None:
        return self._image

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        has_img = self._image is not None and not self._image.isNull()
        pill_bounds = rect
        if has_img:
            iw, ih = self._image.width(), self._image.height()
            scale = min(rect.width() / max(1, iw), rect.height() / max(1, ih))
            w, h = iw * scale, ih * scale
            target = QRectF(rect.center().x() - w / 2, rect.center().y() - h / 2, w, h)
            clip_rect = target.adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(clip_rect, 12, 12)
            p.setClipPath(path)
            p.drawImage(target, self._image)
            pill_bounds = target
        else:
            path = QPainterPath()
            path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
            p.fillPath(path, QColor("#101114"))
            p.setClipPath(path)
            if self._hint:
                p.setPen(QColor("#6C7280"))
                f = QFont()
                f.setPointSize(11)
                p.setFont(f)
                p.drawText(rect, Qt.AlignCenter | Qt.TextWordWrap, self._hint)
        if self._notice:
            p.setClipping(False)
            f = QFont()
            f.setPointSize(9)
            p.setFont(f)
            metrics = p.fontMetrics()
            tw = metrics.horizontalAdvance(self._notice)
            pill = QRectF(pill_bounds.right() - tw - 30, pill_bounds.bottom() - 34, tw + 20, 24)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(24, 26, 32, 200))
            p.drawRoundedRect(pill, 5, 5)
            p.setPen(QColor("#E6E9EF"))
            p.drawText(pill, Qt.AlignCenter, self._notice)
        if self._badge:
            p.setClipping(False)
            f = QFont()
            f.setPointSize(9)
            p.setFont(f)
            metrics = p.fontMetrics()
            tw = metrics.horizontalAdvance(self._badge)
            pill = QRectF(pill_bounds.left() + 14, pill_bounds.top() + 12, tw + 20, 24)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(24, 26, 32, 170))
            p.drawRoundedRect(pill, 5, 5)
            p.setPen(QColor("#E6E9EF"))
            p.drawText(pill, Qt.AlignCenter, self._badge)
        p.end()


# ---------------------------------------------------------------- 线程
class StillJob(QThread):
    """暂停时的单帧渲染。"""

    done = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, media: Path | None, workdir: Path, ass_path: Path,
                 at_ms: int, parent=None):
        super().__init__(parent)
        self.media = media
        self.workdir = workdir
        self.ass_path = ass_path
        self.at_ms = int(at_ms)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._cancelled = False
        self._token = str(time.time_ns())
        self._ass_out: Path | None = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def run(self) -> None:
        proc: subprocess.Popen | None = None
        try:
            index = preview.index_for(self.ass_path)
            # 每次单帧渲染用唯一切片文件：取消旧任务后新任务可以立即开始，
            # 不会互相覆盖 still.ass 造成错帧，也不需要同步等待旧线程退出。
            ass = preview.preview_dir(self.workdir) / f"still_{self._token}.ass"
            self._ass_out = ass
            index.write_slice(ass, self.at_ms, self.at_ms + 1000)
            cmd = preview.still_command(self.media, self.workdir, self.at_ms, ass)
            with self._lock:
                if self._cancelled:
                    return
                proc = subprocess.Popen(
                    cmd, cwd=str(self.workdir), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW)
                self._proc = proc
            try:
                out, err = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.communicate(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if not self._cancelled:
                    raise preview.PreviewError("ffmpeg 渲染单帧超时") from None
                return
            if self._cancelled:
                return
            if proc.returncode != 0 or len(out) != preview.FRAME_BYTES:
                raise preview.PreviewError(
                    "ffmpeg 渲染单帧失败：" + preview.err_tail(err))
            image = QImage(out, preview.PREVIEW_W, preview.PREVIEW_H,
                           preview.PREVIEW_W * 4, QImage.Format_ARGB32).copy()
            self.done.emit(self.at_ms, image)
        except Exception as exc:  # noqa: BLE001
            if not self._cancelled:
                self.failed.emit(self.at_ms, str(exc))
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None
            if self._ass_out is not None:
                try:
                    self._ass_out.unlink(missing_ok=True)
                except OSError:
                    pass
                self._ass_out = None


class StreamReader(QThread):
    """ffmpeg 流式出帧：有界队列背压，播放器按音频时钟取帧。"""

    firstFrame = Signal()
    failed = Signal(str)
    finishedStream = Signal()

    MAX_AHEAD = 6

    def __init__(self, cmd: list[str], workdir: Path, start_ms: int, parent=None):
        super().__init__(parent)
        self.cmd = cmd
        self.workdir = workdir
        self.start_ms = int(start_ms)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._stopped = False
        self._frames: deque[tuple[int, QImage]] = deque()
        self._cond = threading.Condition()
        self._emitted_first = False
        self._error = ""

    def alive(self) -> bool:
        return not self._stopped and self.isRunning()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        with self._cond:
            self._cond.notify_all()

    def take_due(self, clock_ms: int) -> QImage | None:
        """取出所有时间戳 <= clock 的帧，只显示最新的那一张。"""
        due = None
        with self._cond:
            while self._frames and self._frames[0][0] <= clock_ms + 10:
                due = self._frames.popleft()
            if due is not None:
                self._cond.notify_all()
        return due[1] if due is not None else None

    def pop_notice_cleared(self) -> bool:
        return self._emitted_first

    def run(self) -> None:
        proc: subprocess.Popen | None = None
        try:
            with self._lock:
                if self._stopped:
                    return
                proc = subprocess.Popen(
                    self.cmd, cwd=str(self.workdir), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW)
                self._proc = proc
        except OSError as exc:
            self.failed.emit(f"启动 ffmpeg 失败：{exc}")
            return
        try:
            idx = 0
            while not self._stopped:
                assert proc.stdout is not None
                data = proc.stdout.read(preview.FRAME_BYTES)
                if len(data) < preview.FRAME_BYTES:
                    break
                image = QImage(data, preview.PREVIEW_W, preview.PREVIEW_H,
                               preview.PREVIEW_W * 4, QImage.Format_ARGB32).copy()
                ts = self.start_ms + int(round(idx * 1000.0 / preview.PREVIEW_FPS))
                idx += 1
                with self._cond:
                    while len(self._frames) >= self.MAX_AHEAD and not self._stopped:
                        self._cond.wait(0.05)
                    if self._stopped:
                        break
                    self._frames.append((ts, image))
                if idx == 1 and not self._emitted_first:
                    self._emitted_first = True
                    self.firstFrame.emit()
            if not self._stopped:
                err = b""
                try:
                    if proc.stderr is not None:
                        err = proc.stderr.read() or b""
                except (OSError, ValueError):
                    pass
                try:
                    rc = proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    rc = proc.poll()
                if rc not in (0, None):
                    self._error = preview.err_tail(err)
                    self.failed.emit("ffmpeg 播放失败：" + self._error)
                    return
                self.finishedStream.emit()
        finally:
            if self._stopped and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None


# ---------------------------------------------------------------- 代理
class ProxyJob(QThread):
    """生成预览代理：原片 → 960×540 关键帧密集 H.264，一次生成、永久加速。"""

    progressed = Signal(int, str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, media: Path, workdir: Path, duration_ms: int, parent=None):
        super().__init__(parent)
        self.media = media
        self.workdir = workdir
        self.duration_ms = int(duration_ms)
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            meta = preview.build_proxy(
                self.media, self.workdir, self.duration_ms,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                cancelled=lambda: self._cancel)
            self.done.emit(meta)
        except preview.ProxyCancelled:
            pass
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


# ---------------------------------------------------------------- 进度条
class SeekSlider(QSlider):
    """点哪儿跳哪儿；拖动结束才真正 seek。"""

    seekStarted = Signal()
    seekMoved = Signal(int)
    seekFinished = Signal(int)

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setFocusPolicy(Qt.NoFocus)
        self.setRange(0, 1000)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(22)
        self._dragging = False

    def _value_at(self, x: int) -> int:
        width = max(1, self.width())
        ratio = min(1.0, max(0.0, x / width))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self.seekStarted.emit()
            self.setValue(self._value_at(int(event.position().x())))
            self.seekMoved.emit(self.value())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._dragging:
            self.setValue(self._value_at(int(event.position().x())))
            self.seekMoved.emit(self.value())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._dragging and event.button() == Qt.LeftButton:
            self._dragging = False
            self.seekFinished.emit(self.value())
            event.accept()
            return
        super().mouseReleaseEvent(event)


SLIDER_QSS = """
QSlider { background: transparent; min-height: 20px; }
QSlider::groove:horizontal { height: 4px; background: #E5E8EE; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #3482FF; border-radius: 2px; }
QSlider::handle:horizontal {
    width: 12px; height: 12px; margin: -5px 0; border-radius: 6px;
    background: #FFFFFF; border: 2px solid #3482FF;
}
QSlider::handle:horizontal:hover { background: #F2F7FF; }
QSlider::handle:horizontal:disabled { border-color: #C3C9D4; }
"""


# ---------------------------------------------------------------- 播放器
class RenderPlayer(QWidget):
    """⑤ 用的实时渲染播放器。"""

    notified = Signal(str)
    positionChanged = Signal(int)
    doubleClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: dict | None = None
        self.workdir: Path | None = None
        self.ass_path: Path | None = None
        self.media: Path | None = None          # 音频源：原片
        self.frame_media: Path | None = None    # 出帧源：预览代理 / 原片 / None=黑底
        self._duration = 0
        self._position = 0
        self._playing = False
        self._audio_started = False
        self._starting_audio = False
        self._stream: StreamReader | None = None
        self._still: StillJob | None = None
        self._proxy_job: ProxyJob | None = None
        self._proxy_failed = False
        self._anchor_ms = 0
        self._anchor_t = 0.0
        self._seek_pending = False
        self._seek_resume = False
        self._ready = False
        # 预览静帧缓存：key = main.ass 内容哈希 + 40ms 量化预览时间戳 + 出帧视频路径
        self._still_cache: OrderedDict[tuple, QImage] = OrderedDict()
        self._still_cache_limit = 64
        self._ass_hash_cache: tuple[int, int, str] | None = None
        self._ass_hash_loaded: str | None = None
        self._pending_threads: list[QThread] = []

        self._player = None
        self._audio_out = None
        if HAS_MEDIA and QApplication.platformName() != "offscreen":
            try:
                self._player = QMediaPlayer(self)
                self._audio_out = QAudioOutput(self)
                self._audio_out.setVolume(0.8)
                self._player.setAudioOutput(self._audio_out)
                self._player.positionChanged.connect(self._on_audio_position)
                self._player.durationChanged.connect(self._on_audio_duration)
                self._player.mediaStatusChanged.connect(self._on_media_status)
                self._player.errorOccurred.connect(self._on_audio_error)
            except Exception:  # noqa: BLE001
                self._player = None
                self._audio_out = None

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_tick)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(SEEK_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._flush_scrub)

        self._build()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.canvas = VideoCanvas()
        self.canvas.clicked.connect(self._toggle_play)
        self.canvas.doubleClicked.connect(self.doubleClicked.emit)
        lay.addWidget(self.canvas, 1)

        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(10)
        self.btn_play = ToolIconButton("play", "播放 / 暂停（空格）")
        self.btn_play.clicked.connect(self._toggle_play)
        row.addWidget(self.btn_play)

        self.time_label = QLabel("0:00.00 / 0:00.00")
        self.time_label.setStyleSheet(
            "color:#6E7480; font-family:Consolas, 'Cascadia Mono', monospace;"
            " font-size:11.5px;")
        self.time_label.setFixedWidth(116)
        row.addWidget(self.time_label)

        self.slider = SeekSlider()
        self.slider.setStyleSheet(SLIDER_QSS)
        self.slider.seekStarted.connect(self._on_seek_started)
        self.slider.seekMoved.connect(self._on_seek_moved)
        self.slider.seekFinished.connect(self._on_seek_finished)
        row.addWidget(self.slider, 1)

        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(68)
        self.volume.setFocusPolicy(Qt.NoFocus)
        self.volume.setToolTip("音量")
        self.volume.setStyleSheet(SLIDER_QSS)
        self.volume.valueChanged.connect(self._on_volume)
        if self._audio_out is not None:
            row.addWidget(self.volume)
        lay.addLayout(row)
        self._set_enabled(False)

        self._sc_space = QShortcut(QKeySequence(Qt.Key_Space), self)
        self._sc_space.setContext(Qt.WindowShortcut)
        self._sc_space.activated.connect(self._space_toggle)

    def _space_toggle(self) -> None:
        if self.isVisible() and self._ready:
            self._toggle_play()

    def _set_enabled(self, on: bool) -> None:
        self._ready = on
        self.btn_play.setEnabled(on)
        self.slider.setEnabled(on)
        self.volume.setEnabled(on)

    # ------------------------------------------------------------------ 数据
    def _ass_content_hash(self) -> str:
        """main.ass 内容哈希；stat 未变时复用，避免切页反复读 4MB 文件。"""
        path = self.ass_path
        if path is None:
            return ""
        try:
            st = path.stat()
        except OSError:
            return ""
        hit = self._ass_hash_cache
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2]
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return ""
        self._ass_hash_cache = (st.st_mtime_ns, st.st_size, digest)
        return digest

    def _still_key(self, at_ms: int) -> tuple:
        bucket = (max(0, int(at_ms)) // 40) * 40
        media = str(self.frame_media) if self.frame_media else ""
        return (self._ass_content_hash(), bucket, media)

    def _nearest_cached_still(self, at_ms: int,
                             max_delta_ms: int = 300) -> QImage | None:
        ass_hash = self._ass_content_hash()
        media = str(self.frame_media) if self.frame_media else ""
        target = max(0, int(at_ms))
        best_img = None
        best_dist = max_delta_ms + 1
        for (h, ts, m), img in self._still_cache.items():
            if h != ass_hash or m != media or img is None or img.isNull():
                continue
            dist = abs(int(ts) - target)
            if dist < best_dist:
                best_dist = dist
                best_img = img
        return best_img

    def _cache_still(self, key: tuple, image: QImage | None) -> None:
        if image is None or image.isNull():
            return
        self._still_cache[key] = image
        self._still_cache.move_to_end(key)
        while len(self._still_cache) > self._still_cache_limit:
            self._still_cache.popitem(last=False)

    def _restore_cached_still(self) -> bool:
        if not self._ready or self.ass_path is None:
            return False
        if self.frame_media is None and not self.ass_path.is_file():
            return False
        key = self._still_key(self._position)
        image = self._still_cache.get(key)
        if image is None or image.isNull():
            return False
        self._still_cache.move_to_end(key)
        self.canvas.set_image(image)
        self.canvas.set_notice("")
        self._set_time_label()
        self.slider.blockSignals(True)
        self.slider.setValue(max(0, min(self._position, self._duration)))
        self.slider.blockSignals(False)
        return True

    def _cache_visible_frame(self) -> None:
        # 正在渲染新静帧时画布上的可能是旧图，不缓存，避免错帧命中
        if self._still is not None:
            return
        image = self.canvas.image()
        if image is None or image.isNull() or not self._ready:
            return
        try:
            self._cache_still(self._still_key(self._position), image.copy())
        except Exception:  # noqa: BLE001
            pass

    def set_project(self, project: dict | None) -> None:
        # 同一个工程反复进 ⑤ 时不要打断后台的预览代理生成
        same = project is not None and project is self.project
        new_workdir = projects.workdir(project) if project else None
        new_ass = (new_workdir / "main.ass") if new_workdir else None
        new_media = audio.project_media(project) if project else None
        same_assets = (same and self.workdir == new_workdir
                       and self.ass_path == new_ass and self.media == new_media)
        if not same:
            self.shutdown(cancel_proxy=True)
            self._proxy_failed = False
            self._still_cache.clear()
            self._ass_hash_cache = None
            self._ass_hash_loaded = None
        self.project = project
        if not project:
            self._duration = 0
            self._position = 0
            self.canvas.set_badge("")
            self._set_time_label()
            self._set_enabled(False)
            self.canvas.set_hint("打开工程后在这里预览成片效果")
            return

        # 页内切回/选中行：只看内容哈希与缓存，不做任何文件解析或渲染
        if same_assets and self._ready and self.ass_path and self.ass_path.is_file():
            current_hash = self._ass_content_hash()
            if current_hash and current_hash == self._ass_hash_loaded:
                self._position = max(0, min(int(self._position),
                                            int(self._duration or 0)))
                self._set_slider_range()
                self._set_time_label()
                if self._restore_cached_still():
                    return
                # 当前帧尚未缓存：异步补一轮，不阻塞切页
                self.render_still(self._position)
                return

        # 首次进入、工程切换或 main.ass 内容变化：只重建一次元数据
        prev_pos = self._position
        self.workdir = new_workdir
        self.ass_path = new_ass
        self.media = new_media
        self._duration = 0
        self._position = 0
        self.canvas.set_badge("")
        if not self.ass_path.is_file():
            self._set_enabled(False)
            self._set_time_label()
            self.canvas.set_hint("点击应用模板后可在此观看视频")
            return
        info = preview.media_info(self.media)
        self._duration = int(info.get("duration_ms") or 0)
        try:
            index = preview.index_for(self.ass_path)
        except preview.PreviewError as exc:
            self._set_enabled(False)
            self._set_time_label()
            self.canvas.set_hint(str(exc))
            return
        self._duration = self._duration or int(index.max_end or 0)
        if self._duration <= 0:
            self._duration = 30000
        self._ass_hash_loaded = self._ass_content_hash()
        self._set_slider_range()
        self._set_enabled(True)
        self._load_media()
        self._pick_frame_media(info.get("has_video", False))
        default = template_core.preview_time_ms(None, project)
        if same_assets and prev_pos > 0:
            self._position = max(0, min(int(prev_pos),
                                        self._duration - 1))
        else:
            self._position = max(0, min(int(default), self._duration - 1))
        self._set_time_label()
        if self._restore_cached_still():
            return
        self.canvas.set_hint("正在渲染第一帧…")
        self.render_still(self._position)

    def reload(self) -> None:
        """main.ass 重新生成后调用：保留工程，重置播放。"""
        # main.ass 可能沿用相同 mtime/size，必须让预览缓存重新基于新内容计算。
        self._still_cache.clear()
        self._ass_hash_cache = None
        self._ass_hash_loaded = None
        self.set_project(self.project)

    def shutdown(self, cancel_proxy: bool = True) -> None:
        """彻底停止：切工程 / 关窗口时用。"""
        self._playing = False
        self._timer.stop()
        self._debounce.stop()
        self._stop_stream(wait=True)
        self._stop_still(wait=True)
        for thread in list(self._pending_threads):
            try:
                if thread.isRunning():
                    thread.wait(3000)
            except RuntimeError:
                pass
        self._pending_threads.clear()
        if cancel_proxy:
            self._stop_proxy()
        if self._player is not None:
            try:
                self._player.pause()
            except RuntimeError:
                pass
        self._audio_started = False

    def stop_preview(self) -> None:
        """离开 ⑤ 页面：立即取消未完成的静帧/流，但不等待线程退出。"""
        self.pause()
        self._cache_visible_frame()
        self._stop_stream(wait=False)
        self._stop_still(wait=False)

    # ------------------------------------------------------------------ 预览代理
    def _pick_frame_media(self, has_video: bool) -> None:
        """有代理用代理；没有就开后台生成，先用原片顶着。"""
        if not has_video:
            self.frame_media = None
            self.canvas.set_badge("")
            self.btn_play.setEnabled(False)
            return
        self.btn_play.setEnabled(True)
        if preview.proxy_ready(self.workdir, self.media):
            self.frame_media = preview.proxy_path(self.workdir)
            return
        self.frame_media = self.media
        self._start_proxy_job()
        if self._proxy_job is not None:
            self.canvas.set_badge("预览加速准备中…")

    def _start_proxy_job(self) -> None:
        if (self._proxy_job is not None or self._proxy_failed
                or self.media is None or not preview.ffmpeg_path()):
            return
        if self._duration <= 0:
            return
        self.canvas.set_badge("预览加速准备中…")
        job = ProxyJob(self.media, self.workdir, self._duration, self)
        self._proxy_job = job
        job.progressed.connect(lambda pct, msg, j=job: self._on_proxy_progress(pct, msg, j))
        job.done.connect(lambda meta, j=job: self._on_proxy_done(meta, j))
        job.failed.connect(lambda msg, j=job: self._on_proxy_failed(msg, j))
        job.finished.connect(job.deleteLater)
        job.start()

    def _on_proxy_progress(self, pct: int, msg: str, job=None) -> None:
        if (job is not None and job is not self._proxy_job) or self._proxy_job is None:
            return
        text = msg if pct <= 1 else f"预览加速 {pct}%"
        self.canvas.set_badge(text)

    def _on_proxy_done(self, meta: dict, job=None) -> None:
        if job is not None and job is not self._proxy_job:
            return
        self._proxy_job = None
        proxy = preview.proxy_path(self.workdir or Path("."))
        if not proxy.is_file():
            self.canvas.set_badge("")
            return
        self.frame_media = proxy
        self.canvas.set_badge("")
        if self.isVisible() and not self._playing:
            self.render_still(self._position)
        self.notified.emit(f"预览代理已就绪：{meta.get('pipeline', '')}，跳转更快了")

    def _on_proxy_failed(self, msg: str, job=None) -> None:
        if job is not None and job is not self._proxy_job:
            return
        self._proxy_job = None
        self._proxy_failed = True
        self.canvas.set_badge("")
        self.notified.emit(f"预览加速不可用，继续用原片，跳转稍慢：{msg}")

    def _stop_proxy(self) -> None:
        job = self._proxy_job
        self._proxy_job = None
        if job is not None:
            job.cancel()
            if not job.wait(3000):
                # 检测硬解/硬编阶段可能在等子进程，退出时别卡太久
                job.terminate()
                job.wait(1000)

    # ------------------------------------------------------------------ 媒体
    def _load_media(self) -> None:
        if self._player is None or self.media is None:
            return
        try:
            self._player.setSource(QUrl.fromLocalFile(str(self.media)))
        except RuntimeError:
            pass

    def _start_audio(self, at_ms: int) -> None:
        if self._player is None or self._starting_audio:
            return
        status = self._player.mediaStatus()
        loaded = status in (QMediaPlayer.MediaStatus.LoadedMedia,
                            QMediaPlayer.MediaStatus.BufferedMedia,
                            QMediaPlayer.MediaStatus.BufferingMedia)
        if not loaded:
            return
        # play()/setPosition() 可能同步再触发 mediaStatusChanged，挡住重入
        self._starting_audio = True
        try:
            self._player.setPosition(int(at_ms))
            self._player.play()
            self._audio_started = True
        except RuntimeError:
            pass
        finally:
            self._starting_audio = False

    # ------------------------------------------------------------------ 时钟
    def _now(self) -> int:
        if self._playing:
            return self._anchor_ms + int((time.monotonic() - self._anchor_t) * 1000)
        return self._position

    def _on_audio_position(self, pos: int) -> None:
        if self._playing:
            # 以音频为时钟；两次回调之间用单调时钟插值
            if abs(pos - self._now()) > 40 or not self._audio_started:
                self._anchor_ms = int(pos)
                self._anchor_t = time.monotonic()

    def _on_audio_duration(self, dur: int) -> None:
        if dur > 0:
            self._duration = int(dur)
            self._set_slider_range()

    def _on_media_status(self, status) -> None:
        if self._starting_audio:
            return
        if (self._playing and not self._audio_started and self._player is not None
                and status in (QMediaPlayer.MediaStatus.LoadedMedia,
                               QMediaPlayer.MediaStatus.BufferedMedia,
                               QMediaPlayer.MediaStatus.BufferingMedia)):
            self._start_audio(self._now())

    def _on_audio_error(self, _err, text: str) -> None:
        # 没有声卡等情况：静音继续播画面
        self._audio_started = False
        self.notified.emit(f"音频不可用，静音预览：{text}")

    def _on_volume(self, value: int) -> None:
        if self._audio_out is not None:
            self._audio_out.setVolume(value / 100.0)

    # ------------------------------------------------------------------ 进度
    def _set_slider_range(self) -> None:
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(1, self._duration))
        self.slider.setValue(max(0, min(self._position, self._duration)))
        self.slider.blockSignals(False)

    def _set_time_label(self) -> None:
        self.time_label.setText(f"{_fmt(self._position)} / {_fmt(self._duration)}")

    def _set_position(self, ms: int) -> None:
        self._position = max(0, min(int(ms), self._duration))
        self._set_time_label()
        self.slider.blockSignals(True)
        self.slider.setValue(self._position)
        self.slider.blockSignals(False)
        self.positionChanged.emit(self._position)

    def current_position(self) -> int:
        return int(self._position)

    # ------------------------------------------------------------------ 播放
    def _toggle_play(self) -> None:
        if not self._ready:
            return
        if self._playing:
            self.pause()
        elif self._stream is not None and self._stream.alive():
            self._resume()
        else:
            self.play_at(self._position)

    def play_at(self, ms: int) -> None:
        if not self._ready:
            return
        ms = max(0, min(int(ms), self._duration - 1 if self._duration else 0))
        self._stop_still()
        self._stop_stream()
        self._set_position(ms)
        if self._player is not None:
            try:
                self._player.pause()
            except RuntimeError:
                pass
        self._audio_started = False
        try:
            index = preview.index_for(self.ass_path)
            ass = preview.tail_ass(self.workdir, index, ms)
            if self.frame_media is None:
                # 没有视频画面：没有可播放的流，只停在静帧
                self.canvas.set_hint("这个工程没有视频画面，只能逐帧查看")
                self.render_still(ms)
                return
            cmd = preview.stream_command(self.frame_media, self.workdir, ms, ass)
        except preview.PreviewError as exc:
            self.notified.emit(str(exc))
            return
        self.canvas.set_notice("")
        stream = StreamReader(cmd, self.workdir, ms, self)
        stream.firstFrame.connect(lambda s=stream: self._on_stream_ready(s))
        stream.failed.connect(lambda msg, s=stream: self._on_stream_failed(s, msg))
        stream.finishedStream.connect(lambda s=stream: self._on_stream_end(s))
        stream.finished.connect(stream.deleteLater)
        self._stream = stream
        self._track_thread(stream)
        exact = self._still_cache.get(self._still_key(ms))
        preview_img = (exact if (exact is not None and not exact.isNull())
                       else self._nearest_cached_still(ms, max_delta_ms=250))
        if preview_img is not None:
            self.canvas.set_image(preview_img)
        self._playing = True
        self._anchor_ms = ms
        self._anchor_t = time.monotonic()
        self.btn_play.setKind("pause")
        stream.start()
        self._start_audio(ms)
        self._timer.start()

    def _on_stream_ready(self, stream: StreamReader) -> None:
        if stream is not self._stream:
            return
        self.canvas.set_notice("")
        if not self._playing:
            frame = stream.take_due(self._position)
            if frame is not None:
                self._last_frame = frame
                self.canvas.set_frame(frame)
            return
        if not self._audio_started:
            self._start_audio(self._now())

    def _on_stream_failed(self, stream: StreamReader, msg: str) -> None:
        if stream is not self._stream:
            return
        self.canvas.set_notice("渲染失败")
        self.pause()
        self.notified.emit(msg)

    def _on_stream_end(self, stream: StreamReader) -> None:
        if stream is not self._stream:
            return
        # 素材比字幕短：画面停在最后一帧，音频自己走完
        self._stream = None

    def _resume(self) -> None:
        stream = self._stream
        if stream is None or not stream.alive():
            self.play_at(self._position)
            return
        self._playing = True
        self._anchor_ms = self._position
        self._anchor_t = time.monotonic()
        if self._player is not None:
            self._starting_audio = True
            try:
                self._player.setPosition(int(self._position))
                self._player.play()
                self._audio_started = True
            except RuntimeError:
                pass
            finally:
                self._starting_audio = False
        self.btn_play.setKind("pause")
        self._timer.start()

    def pause(self) -> None:
        if not self._playing and self._stream is None:
            return
        pos = self._now() if self._playing else self._position
        self._playing = False
        self._timer.stop()
        self._set_position(pos)
        if self._player is not None:
            try:
                self._player.pause()
            except RuntimeError:
                pass
        self.btn_play.setKind("play")
        # 保留 stream：暂停后帧队列会自然卡住，继续播放时不用重新缓冲
        if not self._playing and (self._stream is None or not self._stream.alive()):
            self._stop_stream()

    def _stop_stream(self, wait: bool = False) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            stream.stop()
            if wait:
                stream.wait(1500)
        self.btn_play.setKind("play")

    def _track_thread(self, thread: QThread) -> None:
        self._pending_threads.append(thread)
        thread.finished.connect(lambda t=thread: self._forget_thread(t))

    def _forget_thread(self, thread: QThread) -> None:
        try:
            self._pending_threads.remove(thread)
        except ValueError:
            pass

    def _stop_still(self, wait: bool = False) -> None:
        job = self._still
        self._still = None
        if job is not None:
            job.cancel()
            if wait:
                job.wait(1500)

    # ------------------------------------------------------------------ 跳转
    def _on_seek_started(self) -> None:
        self._seek_resume = self._playing
        if self._playing:
            self.pause()
        self._stop_stream()
        self._seek_pending = True

    def _on_seek_moved(self, value: int) -> None:
        self._position = max(0, min(int(value), self._duration))
        self._set_time_label()
        self.positionChanged.emit(self._position)
        near = self._nearest_cached_still(self._position, max_delta_ms=300)
        if near is not None:
            self.canvas.set_image(near)
        self._debounce.start()

    def _on_seek_finished(self, value: int) -> None:
        self._debounce.stop()
        self._seek_pending = False
        ms = max(0, min(int(value), self._duration - 1 if self._duration else 0))
        if self._seek_resume:
            self.play_at(ms)
        else:
            self._set_position(ms)
            self.render_still(ms)

    def _flush_scrub(self) -> None:
        if not self._seek_pending:
            return
        self.render_still(self._position)

    def seek_preview(self, ms: int) -> None:
        """外部行列表点击：暂停播放并把画面切到指定时间。"""
        if not self._ready:
            return
        self.pause()
        self._stop_stream(wait=False)
        self._stop_still(wait=False)
        self._set_position(ms)
        self.render_still(ms)

    def render_still(self, ms: int) -> None:
        """暂停状态下把画面切到指定时刻；命中缓存时同步复用，不重跑 ffmpeg。"""
        if not self._ready or self.ass_path is None:
            return
        self._stop_still(wait=False)
        old = self._position
        self._position = max(0, min(int(ms), self._duration))
        self._set_time_label()
        self.slider.blockSignals(True)
        self.slider.setValue(self._position)
        self.slider.blockSignals(False)
        if self._position != old:
            self.positionChanged.emit(self._position)
        key = self._still_key(self._position)
        cached = self._still_cache.get(key)
        if cached is not None and not cached.isNull():
            self._still_cache.move_to_end(key)
            self.canvas.set_image(cached)
            self.canvas.set_notice("")
            return
        near = self._nearest_cached_still(self._position, max_delta_ms=160)
        if near is not None:
            self.canvas.set_image(near)
        job = StillJob(self.frame_media, self.workdir, self.ass_path,
                       self._position, self)
        job.cache_key = key
        job.done.connect(lambda m, img, j=job: self._on_still_done(j, m, img))
        job.failed.connect(lambda m, msg, j=job: self._on_still_failed(j, m, msg))
        job.finished.connect(job.deleteLater)
        self._still = job
        self._track_thread(job)
        job.start()

    def _on_still_done(self, job: StillJob, ms: int, image) -> None:
        key = getattr(job, "cache_key", None)
        if key is not None:
            self._cache_still(key, image)
        if job is not self._still:
            return
        self._still = None
        if self._playing:
            return
        if key != self._still_key(self._position):
            return
        self.canvas.set_image(image)
        self.canvas.set_notice("")

    def _on_still_failed(self, job: StillJob, ms: int, msg: str) -> None:
        if job is not self._still:
            return
        self._still = None
        self.canvas.set_notice("渲染失败")
        self.notified.emit(msg)

    # ------------------------------------------------------------------ 主循环
    def _on_tick(self) -> None:
        if not self._playing:
            self._timer.stop()
            return
        clock = self._now()
        stream = self._stream
        if stream is not None:
            image = stream.take_due(clock)
            if image is not None:
                self.canvas.set_image(image)
        if self._duration and clock >= self._duration + 120:
            self._position = self._duration
            self._playing = False
            self._timer.stop()
            self._set_position(self._duration)
            self.btn_play.setKind("play")
            self._stop_stream()
            if self._player is not None:
                try:
                    self._player.pause()
                except RuntimeError:
                    pass
            return
        self._set_position(clock)

    # ------------------------------------------------------------------ 事件
    def hideEvent(self, event):  # noqa: N802
        self.pause()
        self._cache_visible_frame()
        # 切页立即取消，不等待线程/ffmpeg 退出
        self._stop_stream(wait=False)
        self._stop_still(wait=False)
        super().hideEvent(event)
