"""歌词样式组编辑弹窗。"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QRectF, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QImage, QPainter, QPen,
)
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

try:
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    _HAS_MULTIMEDIA = True
except Exception:  # noqa: BLE001
    QMediaPlayer = QVideoSink = None  # type: ignore
    _HAS_MULTIMEDIA = False

from core import (
    assfile, preview as preview_core, preview_encode as preview_encode_core,
    settings, styles as style_lib,
    template as template_core, template_library, timing as timing_core,
)
from . import dialogs
from .miuix import MiuixCheckBox, MiuixComboBox, MiuixSpinBox
from .widgets import Card, Segmented, button


_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _to_int(val, default: int) -> int:
    if val in (None, ""):
        return default
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default

_ALIGN_ROWS = (
    (7, "7 左上"), (8, "8 中上"), (9, "9 右上"),
    (4, "4 左中"), (5, "5 正中"), (6, "6 右中"),
    (1, "1 左下"), (2, "2 中下"), (3, "3 右下"),
)

_PREVIEW_W = 1920
_PREVIEW_H = 1080
_PREVIEW_FPS = 60
_PREVIEW_PARTS = 4
_SWEEP_TARGET_MS = 2000
_PREVIEW_TAIL_MS = 200

_MODE_DUAL = "双行交错"
_MODE_SINGLE = "单个样式"
_TRANS_OFF = "无翻译"
_TRANS_ON = "有翻译"
_GROUP_NO_TRANS = "no_trans"
_GROUP_WITH_TRANS = "with_trans"
_GROUP_LABELS = {
    _GROUP_NO_TRANS: _TRANS_OFF,
    _GROUP_WITH_TRANS: _TRANS_ON,
}
_PREVIEW_ENCODER_ARGS = preview_encode_core.PREVIEW_ENCODER_ARGS
_ENCODER_LABELS = preview_encode_core.ENCODER_LABELS

DEFAULT_TEST_MAIN_1 = "{君|きみ}の{声|こえ}が{聞|き}こえる"
DEFAULT_TEST_MAIN_2 = "{明日|あした}へ{歌|うた}を{届|とど}けよう"
DEFAULT_TEST_TRANS_1 = "听见你的声音"
DEFAULT_TEST_TRANS_2 = "把歌声送到明天"

_FURI_GROUP_RE = re.compile(r"\{([^{}|]+)\|([^{}|]+)\}")


def _preview_encoder() -> str:
    """复用统一编码器探测（仅 CPU 设备设置时强制 CPU）。"""
    return preview_encode_core.preview_encoder()


def _preview_encoder_args(encoder: str) -> list[str]:
    return preview_encode_core.encoder_args(encoder)


def _run_preview_encoders(primary: str, attempt, *,
                          cancelled=None, fallback=None) -> bool:
    """先试显卡编码，失败后只回退一次 CPU。"""
    return preview_encode_core.run_preview_encoders(
        primary, attempt, cancelled=cancelled, fallback=fallback)


def _is_kana(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3041 <= code <= 0x309F
        or 0x30A0 <= code <= 0x30FF
        or 0x31F0 <= code <= 0x31FF
        or 0xFF66 <= code <= 0xFF9F
    )


def _sanitize_test_line(text: str, *, plain: bool = False) -> str:
    """清理换行和制表符，避免测试文本破坏 ASS。"""
    t = str(text or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    t = t.strip()
    if plain:
        t = t.replace("{", "｛").replace("}", "｝")
    return t[:200]


def _parse_test_units(text: str) -> list[str]:
    """拆分测试文本。空格归入下一个单元。"""
    src = _sanitize_test_line(text)
    units: list[str] = []
    pending = ""
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch.isspace():
            pending += " "
            i += 1
            continue
        if ch == "{":
            m = _FURI_GROUP_RE.match(src, i)
            if m:
                units.append(pending + m.group(1) + "|" + m.group(2))
                pending = ""
                i = m.end()
                continue
            i += 1
            continue
        if ch in "}|":
            i += 1
            continue
        if not _is_kana(ch):
            j = i
            while (j < n and src[j] not in "{}|" and not src[j].isspace()
                   and not _is_kana(src[j])):
                j += 1
            if j < n and src[j] == "|":
                k = j + 1
                while k < n and _is_kana(src[k]):
                    k += 1
                if k > j + 1:
                    units.append(pending + src[i:k])
                    pending = ""
                    i = k
                    continue
        if ch.isascii() and ch.isalnum():
            j = i
            while j < n and src[j].isascii() and src[j].isalnum():
                j += 1
            units.append(pending + src[i:j])
            pending = ""
            i = j
            continue
        units.append(pending + ch)
        pending = ""
        i += 1
    return units


def _uniform_k(unit_counts: list[int]) -> int:
    """按最长行计算均 k 值。"""
    top = max([c for c in unit_counts if c > 0] or [1])
    k = int(round((_SWEEP_TARGET_MS / 10.0) / top))
    return max(8, min(80, k))


def _karaoke_text(units: list[str], k: int) -> str:
    return "".join(f"{{\\k{k}}}{u}" for u in units)


def _preview_line_text(units: list[str], k: int, fill_ms: int) -> str:
    """补空 k 到目标扫字时长。"""
    text = _karaoke_text(units, k)
    gap = max(0, int(fill_ms) - len(units) * k * 10)
    if gap >= 10:
        text += f"{{\\k{gap // 10}}}"
    return text


def _preview_chunks(start_frame: int, n_frames: int,
                    parts: int = _PREVIEW_PARTS) -> list[tuple[int, int]]:
    """按帧切分预览渲染任务 → core.preview_encode。"""
    return preview_encode_core.preview_chunks(start_frame, n_frames, parts)


def _preview_filter(start_frame: int, n_frames: int) -> str:
    """生成只渲染目标时间段的滤镜链。"""
    start = start_frame / _PREVIEW_FPS
    end = (start_frame + n_frames) / _PREVIEW_FPS
    return (
        f"trim=start={start:.6f}:end={end:.6f},"
        f"subtitles=out.ass:original_size={_PREVIEW_W}x{_PREVIEW_H},"
        "setpts=PTS-STARTPTS,"
        f"fps={_PREVIEW_FPS}")


def _build_preview_events(
        units1: list[str], units2: list[str],
        trans1: str, trans2: str,
        main_styles: list[str], trans_styles: list[str],
        *, single_mode: bool, k: int, speed: int,
        with_trans: bool) -> dict:
    """生成主词和翻译预览事件与循环窗口。"""
    dual = not single_mode and len(main_styles) >= 2
    s1 = main_styles[0]
    s2 = main_styles[1] if dual else s1
    tr1 = trans_styles[0] if (with_trans and trans_styles) else ""
    tr2 = (trans_styles[1] if len(trans_styles) >= 2 else tr1) if tr1 else ""
    fill = max(600, len(units1) * k * 10,
               (len(units2) * k * 10) if dual else 0)
    events: list[assfile.Event] = []
    if dual:
        rows: list[dict] = []
        for index in range(5):
            first = index % 2 == 0
            units = units1 if first else units2
            rows.append({
                "start": index * fill,
                "end": (index + 1) * fill,
                "text": _preview_line_text(units, k, fill),
                "style": s1 if first else s2,
                "trans_style": tr1 if first else tr2,
                "translation": (trans1 if first else trans2) if with_trans else "",
                "actor": "",
                "translation_actors": [],
                "effect": "karaoke",
            })
        converted, _intros = timing_core.interleave(
            rows, [s1, s2], advance=0, extend=_PREVIEW_TAIL_MS,
            sep=10 ** 9, countdown=False)
        used = converted[1:]  # 第 0 行不在播放窗口内
        for row in used:
            events.append(assfile.Event(
                layer=0, start=int(row["start"]), end=int(row["end"]),
                style=str(row["style"]), name="预览", effect="karaoke",
                text=str(row["text"]), comment=False))
        if with_trans and tr1:
            events.extend(template_core._translation_source_from_rows(used, speed))
        window_start = 2 * fill
        window_end = 4 * fill
        return {"events": events, "window_start": window_start,
                "window_end": window_end, "doc_end": window_end}

    # 单个样式：用 2 句顺序播完 overlay 后在同一框内刷新下一句
    single_rows = []
    for index in range(2):
        units = units1 if index == 0 else units2
        single_rows.append({
            "start": index * fill,
            "end": (index + 1) * fill,
            "text": _preview_line_text(units, k, fill),
            "style": s1,
            "trans_style": tr1,
            "translation": (trans1 if index == 0 else trans2) if with_trans else "",
            "actor": "",
            "translation_actors": [],
            "effect": "karaoke",
        })
    converted, _intros = timing_core.interleave(
        single_rows, [s1], advance=0, extend=_PREVIEW_TAIL_MS,
        sep=10 ** 9, countdown=False)
    for row in converted:
        events.append(assfile.Event(
            layer=0, start=int(row["start"]), end=int(row["end"]),
            style=str(row["style"]), name="预览", effect="karaoke",
            text=str(row["text"]), comment=False))
    exit_ms = 0
    if with_trans and tr1:
        events.extend(template_core._translation_source_from_rows(converted, speed))
        tail_trans = str(converted[-1].get("translation") or "").strip()
        exit_ms = (len(tail_trans)
                   * template_core._translation_k_cs(speed) * 10)
    total = int(converted[-1]["end"]) + exit_ms
    return {"events": events, "window_start": 0, "window_end": total,
            "doc_end": total}


_DETACHED_WORKERS: list["_RealPreviewWorker"] = []


def _forget_worker(worker) -> None:
    try:
        _DETACHED_WORKERS.remove(worker)
    except ValueError:
        pass


def _unlink_preview_file(path: Path, attempts: int = 4) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    if path.exists() and attempts > 0:
        QTimer.singleShot(
            250, lambda: _unlink_preview_file(path, attempts - 1))


def _remove_preview_dir(path: Path, attempts: int = 4) -> None:
    shutil.rmtree(path, ignore_errors=True)
    if path.exists() and attempts > 0:
        QTimer.singleShot(
            250, lambda: _remove_preview_dir(path, attempts - 1))


class _RealPreviewWorker(QThread):
    """后台生成预览视频。"""

    rendered = Signal(int, object, str)

    def __init__(self, seq: int, styles: list[dict], *,
                 preview_with_trans: bool, single_mode: bool,
                 test_texts: dict | None = None,
                 template_path: str | Path | None = None,
                 translation_speed: int = 3,
                 video_path: str | Path | None = None,
                 encoder: str | None = None, parent=None):
        super().__init__(parent)
        self.seq = int(seq)
        self.styles = [dict(s) for s in styles]
        self.preview_with_trans = bool(preview_with_trans)
        self.single_mode = bool(single_mode)
        self.test_texts = dict(test_texts or {})
        self.template_path = str(template_path) if template_path else ""
        self.translation_speed = int(translation_speed or 3)
        self.video_path = Path(video_path) if video_path else None
        self.encoder = str(encoder or "").strip().lower()
        self._cancelled = False
        self._proc_lock = threading.Lock()
        self._procs: list[subprocess.Popen] = []

    def cancel(self) -> None:
        self._cancelled = True
        with self._proc_lock:
            procs = list(self._procs)
        for proc in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

    def run(self) -> None:
        if self._cancelled:
            return
        if not _HAS_MULTIMEDIA:
            self.rendered.emit(self.seq, None, "缺少 QtMultimedia，无法播放预览")
            return
        info = template_core.toolchain_info()
        ff = preview_core.ffmpeg_path()
        if not info.get("ok") or not ff:
            self.rendered.emit(self.seq, None, "未检测到 aegisub-cli / ffmpeg，已显示排版示意图")
            return
        cli = Path(info["cli"])
        lua = Path(info["automation"]) / "autoload" / "kara-templater.lua"
        if not cli.is_file() or not lua.is_file():
            self.rendered.emit(self.seq, None, "缺少 kara-templater.lua，已显示排版示意图")
            return

        video_path = self.video_path
        if video_path is None:
            fd, tmp_name = tempfile.mkstemp(prefix="hanakara_style_preview_", suffix=".mp4")
            os.close(fd)
            video_path = Path(tmp_name)
        success = False
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                template_file = (
                    Path(self.template_path) if self.template_path
                    else Path(str(template_library.default_template().get("path") or ""))
                )
                warnings: list[str] = []
                if not template_file.is_file():
                    template_file = template_core.builtin_template()
                    warnings.append("指定模板不存在，改用内置模板")
                try:
                    doc = assfile.load(template_file)
                except Exception as exc:  # noqa: BLE001
                    doc = assfile.load(template_core.builtin_template())
                    warnings.append(f"指定模板读取失败，改用内置模板：{exc}")
                doc.info["PlayResX"] = "1920"
                doc.info["PlayResY"] = "1080"

                if self.preview_with_trans:
                    active_styles = [
                        s for s in self.styles
                        if not str(s.get("Name") or "").endswith("无翻译")
                    ]
                else:
                    no_trans = [
                        s for s in self.styles
                        if str(s.get("Name") or "").endswith("无翻译")
                    ]
                    active_styles = no_trans or [
                        s for s in self.styles
                        if not str(s.get("Name") or "").endswith("翻译")
                    ]

                main_names: list[str] = []
                trans_names: list[str] = []
                for st_dict in active_styles:
                    name = str(st_dict.get("Name") or "").strip()
                    if not name:
                        continue
                    existing = doc.style(name)
                    if existing is not None:
                        existing.values.update(st_dict)
                    else:
                        doc.styles.append(assfile.Style(st_dict))
                    if name.endswith("翻译") and not name.endswith("无翻译"):
                        trans_names.append(name)
                    else:
                        main_names.append(name)

                if not main_names:
                    self.rendered.emit(self.seq, None, "无可用预览样式")
                    return

                template_core._ensure_template_style_hooks(
                    doc, set(main_names), set(trans_names), None, replace=True)
                if trans_names:
                    # 翻译样式统一 Spacing=0、ScaleX=100、Encoding=1
                    template_core._normalize_translation_metrics(
                        doc, None, set(trans_names))
                template_core._prune_unused_template_features(
                    doc,
                    has_intro=False,
                    has_trans=bool(trans_names),
                    has_progress=False,
                    has_sweep=False,
                    used_styles={"Default"} | set(main_names) | set(trans_names),
                )
                doc.events = [
                    ev for ev in doc.events
                    if ev.comment and ev.name != "line_scroll"
                ]
                if (self.preview_with_trans and trans_names
                        and not any(ev.comment and "fxgroup trans" in ev.effect
                                    for ev in doc.events)):
                    warnings.append("当前模板没有翻译模板，翻译不会显示")

                # 测试文本为空时使用默认示例
                texts = self.test_texts
                m1 = _sanitize_test_line(texts.get("main1", ""))
                m2 = _sanitize_test_line(texts.get("main2", ""))
                t1 = _sanitize_test_line(texts.get("trans1", ""), plain=True)
                t2 = _sanitize_test_line(texts.get("trans2", ""), plain=True)
                units1 = _parse_test_units(m1)
                if not units1:
                    units1 = _parse_test_units(DEFAULT_TEST_MAIN_1)
                units2 = [] if self.single_mode else _parse_test_units(m2)
                if not self.single_mode and not units2:
                    units2 = _parse_test_units(DEFAULT_TEST_MAIN_2)
                if self.preview_with_trans:
                    if not t1:
                        t1 = _sanitize_test_line(DEFAULT_TEST_TRANS_1, plain=True)
                    if not self.single_mode and not t2:
                        t2 = _sanitize_test_line(DEFAULT_TEST_TRANS_2, plain=True)
                counts = [len(u) for u in (units1, units2) if u]
                k = _uniform_k(counts)
                dual = (not self.single_mode) and len(main_names) >= 2
                with_trans = self.preview_with_trans and bool(trans_names)
                built = _build_preview_events(
                    units1, units2, t1, t2,
                    main_names, trans_names,
                    single_mode=not dual, k=k,
                    speed=self.translation_speed, with_trans=with_trans)
                doc.events.extend(built["events"])
                window_start = int(built["window_start"])
                window_end = int(built["window_end"])

                video_path.parent.mkdir(parents=True, exist_ok=True)
                src_ass = tmp_dir / "src.ass"
                out_ass = tmp_dir / "out.ass"
                assfile.save(doc, src_ass)

                cli_proc = subprocess.Popen(
                    [str(cli), "--loglevel", "1", "--automation", str(lua),
                     str(src_ass), str(out_ass), template_core.TEMPLATE_MACRO],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    creationflags=_CREATE_NO_WINDOW,
                )
                with self._proc_lock:
                    self._procs.append(cli_proc)
                cli_started = time.monotonic()
                cli_timed_out = False
                try:
                    while True:
                        try:
                            cli_proc.communicate(timeout=0.2)
                            break
                        except subprocess.TimeoutExpired:
                            if self._cancelled:
                                cli_proc.kill()
                                cli_proc.communicate()
                                return
                            if time.monotonic() - cli_started > 40:
                                cli_proc.kill()
                                cli_proc.communicate()
                                cli_timed_out = True
                                break
                finally:
                    with self._proc_lock:
                        if cli_proc in self._procs:
                            self._procs.remove(cli_proc)
                if self._cancelled:
                    return
                if cli_timed_out or cli_proc.returncode != 0 or not out_ass.is_file():
                    msg = "aegisub-cli 渲染超时，显示排版示意图" if cli_timed_out else "aegisub-cli 渲染失败，显示排版示意图"
                    self.rendered.emit(self.seq, None, msg)
                    return

                fps = _PREVIEW_FPS
                frame_ms = 1000.0 / fps
                doc_end = int(built.get("doc_end", window_end))
                if dual and window_end > window_start:
                    start_frame = int(math.ceil(window_start / frame_ms - 1e-9))
                    n_frames = max(2, int(round((window_end - window_start) / frame_ms)))
                else:
                    total_ms = max(1200, window_end, doc_end)
                    start_frame = 0
                    n_frames = max(2, int(round(total_ms * fps / 1000.0)))

                encoder = (
                    self.encoder if self.encoder in _PREVIEW_ENCODER_ARGS
                    else _preview_encoder())

                def attempt(enc: str) -> bool:
                    return self._encode_chunks(
                        ff, tmp_dir, start_frame, n_frames, video_path, enc)

                def fallback(enc: str) -> None:
                    label = _ENCODER_LABELS.get(enc, enc.upper())
                    warnings.append(f"{label} 编码失败，已回退 CPU")

                encoded = _run_preview_encoders(
                    encoder, attempt, cancelled=lambda: self._cancelled,
                    fallback=fallback)
                if self._cancelled:
                    return
                if not encoded:
                    status = "ffmpeg 渲染失败，显示排版示意图"
                    if warnings:
                        status += "；" + "；".join(dict.fromkeys(warnings))
                    self.rendered.emit(self.seq, None, status)
                    return

                if dual:
                    mode_text = ("双行交错 + 翻译渐变" if with_trans
                                 else "双行交错逐音滚动")
                else:
                    mode_text = ("逐音滚动 + 翻译渐变" if with_trans
                                 else "逐音滚动")
                status = f"libass 渲染 · {mode_text} · 1920×1080 60fps"
                if warnings:
                    status += "；" + "；".join(dict.fromkeys(warnings))
                duration_ms = int(round(n_frames * 1000.0 / fps))
                success = True
                self.rendered.emit(self.seq, {
                    "video": str(video_path),
                    "duration_ms": duration_ms,
                    "frames": n_frames,
                    "fps": fps,
                    "width": _PREVIEW_W,
                    "height": _PREVIEW_H,
                }, status)
        except Exception as exc:  # noqa: BLE001
            self.rendered.emit(self.seq, None, f"实时预览异常：{exc}")
        finally:
            if not success:
                try:
                    video_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _encode_chunks(self, ff: str, tmp_dir: Path, start_frame: int,
                       n_frames: int, video_path: Path, encoder: str) -> bool:
        return preview_encode_core.encode_preview_chunks(
            ff, tmp_dir, start_frame, n_frames, video_path, encoder,
            source_width=_PREVIEW_W, source_height=_PREVIEW_H, fps=_PREVIEW_FPS,
            filter_for_chunk=_preview_filter,
            background="#181C24", parts=_PREVIEW_PARTS,
            cancelled=lambda: self._cancelled,
            proc_lock=self._proc_lock, procs=self._procs,
        )



class _LayoutPreviewCanvas(QWidget):
    """16:9 预览画布。"""

    playbackFailed = Signal(str)
    playbackPausedChanged = Signal(bool)
    clicked = Signal()
    doubleClicked = Signal()

    def __init__(self, parent=None, *, compact: bool = True):
        super().__init__(parent)
        self._styles: list[dict] = []
        self._image: QImage | None = None
        self._video_path = ""
        self._player = None
        self._sink = None
        self._user_paused = False
        self._loop_restart_pending = False
        self._pending_seek_pos: int | None = None
        self._pending_restore_paused = False
        if compact:
            self.setMinimumSize(400, 240)
            self.setFixedHeight(260)
        else:
            self.setMinimumSize(480, 270)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def _init_player(self) -> None:
        self._player = QMediaPlayer(self)
        self._sink = QVideoSink(self)
        self._player.setVideoOutput(self._sink)
        self._sink.videoFrameChanged.connect(self._on_video_frame)
        self._player.errorOccurred.connect(self._on_player_error)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)
        self._player.playbackStateChanged.connect(self._on_playback_state_changed)
        self._player.setLoops(QMediaPlayer.Infinite)

    def set_styles(self, styles: list[dict]) -> None:
        self._styles = list(styles or [])
        self.update()

    def is_paused(self) -> bool:
        return bool(self._user_paused)

    def set_video(self, path: str | Path, *, preserve_position: bool = False) -> None:
        was_playing_same_session = (
            preserve_position and self._player is not None and bool(self._video_path)
        )
        if was_playing_same_session:
            try:
                self._pending_seek_pos = max(0, int(self._player.position()))
            except (TypeError, RuntimeError):
                self._pending_seek_pos = 0
            self._pending_restore_paused = bool(self._user_paused)
        else:
            self._pending_seek_pos = None
            self._pending_restore_paused = False
            self._user_paused = False
        self._video_path = str(path)
        if not was_playing_same_session:
            self._image = None
        self._loop_restart_pending = False
        if self._player is None and _HAS_MULTIMEDIA:
            self._init_player()
        if self._player is None:
            self.update()
            self.playbackFailed.emit("缺少 QtMultimedia，无法播放预览")
            return
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(self._video_path))
        self._player.setLoops(QMediaPlayer.Infinite)
        if was_playing_same_session:
            self._user_paused = self._pending_restore_paused
            if not self._pending_restore_paused:
                self._player.play()
        else:
            self._player.play()
            self.playbackPausedChanged.emit(False)
        self.update()

    def clear_video(self) -> None:
        self._video_path = ""
        self._image = None
        self._user_paused = False
        self._loop_restart_pending = False
        self._pending_seek_pos = None
        self._pending_restore_paused = False
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self.playbackPausedChanged.emit(False)
        self.update()

    def stop_playback(self) -> None:
        self._user_paused = True
        if self._player is not None:
            self._player.pause()
        self.playbackPausedChanged.emit(True)

    def resume_playback(self) -> None:
        self._user_paused = False
        if self._player is not None and self._video_path:
            self._player.play()
        self.playbackPausedChanged.emit(False)

    def toggle_playback(self) -> None:
        if self._player is None or not self._video_path:
            return
        if self._player.playbackState() == QMediaPlayer.PlayingState:
            self._user_paused = True
            self._player.pause()
            self.playbackPausedChanged.emit(True)
        else:
            self._user_paused = False
            self._player.play()
            self.playbackPausedChanged.emit(False)

    def _schedule_loop_restart(self) -> None:
        if (self._loop_restart_pending or self._user_paused
                or not self._video_path or self._player is None):
            return
        self._loop_restart_pending = True
        QTimer.singleShot(0, self._restart_loop)

    def _restart_loop(self) -> None:
        self._loop_restart_pending = False
        if self._player is None or self._user_paused or not self._video_path:
            return
        self._player.setPosition(0)
        self._player.play()

    def _on_media_status_changed(self, status) -> None:
        if QMediaPlayer is None:
            return
        if (self._pending_seek_pos is not None
                and self._player is not None
                and status in (QMediaPlayer.MediaStatus.LoadedMedia,
                               QMediaPlayer.MediaStatus.BufferedMedia)):
            pos = self._pending_seek_pos
            restore_paused = self._pending_restore_paused
            self._pending_seek_pos = None
            self._player.setPosition(pos)
            if restore_paused:
                self._player.pause()
            else:
                self._player.play()
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._schedule_loop_restart()

    def _on_playback_state_changed(self, state) -> None:
        if (QMediaPlayer is not None
                and self._player is not None
                and state == QMediaPlayer.PlaybackState.StoppedState
                and self._player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia):
            self._schedule_loop_restart()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _on_video_frame(self, frame) -> None:
        if not self._video_path:
            return
        image = frame.toImage()
        if not image.isNull():
            self._image = image
            self.update()

    def _on_player_error(self, *_args) -> None:
        if not self._video_path:
            return
        message = ""
        if len(_args) > 1:
            message = str(_args[1])
        elif _args:
            message = str(_args[0])
        self._video_path = ""
        self._image = None
        self.update()
        self.playbackFailed.emit(message or "预览播放失败")

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._player is not None and self._video_path:
            self._player.play()

    def hideEvent(self, event) -> None:  # noqa: N802
        if self._player is not None and self._video_path:
            self._player.pause()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        cw = min(w - 8, int((h - 8) * 16 / 9))
        ch = int(cw * 9 / 16)
        ox = float(int((w - cw) / 2))
        oy = float(int((h - ch) / 2))
        canvas = QRectF(ox, oy, cw, ch)

        image = self._image
        if image is not None and not image.isNull():
            iw, ih = image.width(), image.height()
            scale = min(cw / iw, ch / ih)
            dw, dh = iw * scale, ih * scale
            px = round(ox + (cw - dw) / 2.0)
            py = round(oy + (ch - dh) / 2.0)
            p.drawImage(QRectF(px, py, round(dw), round(dh)), image)
            p.setPen(QPen(QColor("#D5DCE8"), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(canvas, 8, 8)
            p.end()
            return

        p.setPen(QPen(QColor("#D5DCE8"), 1.2))
        p.setBrush(QColor("#1A1F2B"))
        p.drawRoundedRect(canvas, 8, 8)

        sx = cw / 1920.0
        sy = ch / 1080.0
        p.setPen(QPen(QColor(255, 255, 255, 28), 1, Qt.DashLine))
        p.drawLine(ox + cw / 2, oy + 8, ox + cw / 2, oy + ch - 8)
        p.drawLine(ox + 8, oy + ch / 2, ox + cw - 8, oy + ch / 2)

        for st in self._styles:
            name = str(st.get("Name") or "")
            is_trans = name.endswith("翻译") and not name.endswith("无翻译")
            align = _to_int(st.get("Alignment"), 1)
            ml = _to_int(st.get("MarginL"), 0) * sx
            mr = _to_int(st.get("MarginR"), 0) * sx
            mv = _to_int(st.get("MarginV"), 0) * sy
            fsize = max(8.0, _to_int(st.get("Fontsize"), 60) * sy * 0.9)
            box_h = max(14.0, fsize * 1.15)
            box_w = max(56.0, min(cw * 0.48, (cw - ml - mr) * 0.62))

            col = (align - 1) % 3
            row = (align - 1) // 3
            bx = ox + ml if col == 0 else (ox + cw - mr - box_w if col == 2 else ox + ml + max(0.0, (cw - ml - mr - box_w) / 2.0))
            by = oy + mv if row == 2 else (oy + ch - mv - box_h if row == 0 else oy + (ch - box_h) / 2.0)
            bx = max(ox + 4, min(ox + cw - box_w - 4, bx))
            by = max(oy + 4, min(oy + ch - box_h - 4, by))
            rect = QRectF(bx, by, box_w, box_h)

            fill = QColor(110, 175, 255, 58) if not is_trans else QColor(255, 198, 109, 55)
            border = QColor("#67A8FF") if not is_trans else QColor("#FFC46B")
            p.setPen(QPen(border, 1.2))
            p.setBrush(fill)
            p.drawRoundedRect(rect, 5, 5)

            font = QFont(self.font())
            font.setPixelSize(max(9, min(14, int(box_h * 0.62))))
            font.setBold(not is_trans)
            p.setFont(font)
            p.setPen(QColor("#F4F7FC"))
            align_flag = (
                Qt.AlignLeft if col == 0 else (Qt.AlignRight if col == 2 else Qt.AlignHCenter)
            ) | Qt.AlignVCenter
            p.drawText(rect.adjusted(6, 0, -6, 0), align_flag,
                       f"{name} {st.get('Fontsize')}pt")

        p.end()


class _PreviewViewerDialog(dialogs.MiuixDialog):
    """独立预览窗口。"""

    def __init__(self, parent, video_path: str | Path):
        super().__init__(
            parent,
            title="预览",
            subtitle="1920×1080 60fps",
            surface="root",
            resizable=True,
        )
        self.resize(1440, 900)
        self.canvas = _LayoutPreviewCanvas(self, compact=False)
        self.canvas.setToolTip("单击暂停")
        self.canvas.clicked.connect(self.canvas.toggle_playback)
        self.canvas.playbackFailed.connect(self._on_playback_failed)
        self.finished.connect(self._on_finished)
        self.body.addWidget(self.canvas, 1)
        self.canvas.set_video(video_path)

    def _on_playback_failed(self, message: str) -> None:
        self.set_header("预览", message or "预览播放失败")

    def _on_finished(self, _result: int = 0) -> None:
        self.canvas.clear_video()


class StyleCreatorDialog(dialogs.MiuixDialog):
    """歌词样式组编辑弹窗。"""

    def __init__(self, existing_names: set[str] | None = None,
                 base_main: dict | None = None,
                 base_trans: dict | None = None,
                 edit_group: dict | None = None,
                 template_path: str | Path | None = None,
                 translation_speed: int = 3,
                 parent=None):
        track_label = str((edit_group or {}).get("track_name") or "").strip()
        dlg_title = f"编辑样式组 · {track_label}" if edit_group else "新建歌词样式"
        super().__init__(
            parent,
            title=dlg_title,
            surface="root",
            resizable=True,
        )
        self.resize(1060, 760)
        self._existing = {str(n).strip() for n in (existing_names or set()) if str(n).strip()}
        self._edit_group = dict(edit_group) if edit_group else None
        self._base_main = dict(base_main) if base_main else None
        self._base_trans = dict(base_trans) if base_trans else None
        self._template_path = (
            str(template_path) if template_path
            else str(template_library.default_template().get("path") or "")
        )
        self._translation_speed = max(1, min(50, int(translation_speed or 3)))
        self._result_styles: list[dict] = []
        self._single_align = 2
        self._preview_seq = 0
        self._workers: dict[str, _RealPreviewWorker] = {}
        self._preview_dir: Path | None = None
        self._videos: dict[str, Path] = {}
        self._statuses: dict[str, str] = {}
        self._ready_groups: set[str] = set()
        self._pending_groups: set[str] = set()
        self._errors: dict[str, str] = {}
        self._displayed_group = _GROUP_NO_TRANS
        self._displayed_video_path: Path | None = None
        self._initial_preview_started = False

        self.mode_seg = Segmented([_MODE_DUAL, _MODE_SINGLE], _MODE_DUAL)
        self.mode_seg.changed.connect(self._on_mode_changed)
        self.body.addWidget(self.mode_seg, 0, Qt.AlignLeft)

        split = QHBoxLayout()
        split.setSpacing(14)

        # 左侧
        left_col = QVBoxLayout()
        left_col.setSpacing(10)

        # 共用基础
        base_card = Card("共用基础")
        base_card.v.setContentsMargins(14, 10, 14, 12)
        base_card.v.setSpacing(8)
        base_grid = QGridLayout()
        base_grid.setHorizontalSpacing(10)
        base_grid.setVerticalSpacing(8)

        self.lbl_name1 = QLabel("第1行 左下")
        self.name1_edit = QLineEdit("K5")
        self.lbl_name2 = QLabel("第2行 右下")
        self.name2_edit = QLineEdit("K6")
        base_grid.addWidget(self.lbl_name1, 0, 0)
        base_grid.addWidget(self.name1_edit, 0, 1)
        base_grid.addWidget(self.lbl_name2, 0, 2)
        base_grid.addWidget(self.name2_edit, 0, 3)

        fonts = sorted(set(QFontDatabase.families()))
        default_main_font, default_trans_font = style_lib.resolve_default_fonts()
        def_main_font = str((self._base_main or {}).get("Fontname") or default_main_font)
        def_main_size = _to_int((self._base_main or {}).get("Fontsize"), 100)
        def_trans_font = str((self._base_trans or {}).get("Fontname") or default_trans_font)
        def_trans_size = _to_int((self._base_trans or {}).get("Fontsize"), 62)

        self.font_main_combo = self._make_font_combo(fonts, def_main_font)
        self.near_spin = MiuixSpinBox()
        self.near_spin.setRange(0, 960)
        self.near_spin.setSingleStep(10)
        self.near_spin.setValue(340)
        self.far_spin = MiuixSpinBox()
        self.far_spin.setRange(0, 960)
        self.far_spin.setSingleStep(10)
        self.far_spin.setValue(30)

        base_grid.addWidget(QLabel("主词字体"), 1, 0)
        base_grid.addWidget(self.font_main_combo, 1, 1, 1, 3)
        margin_row = QHBoxLayout()
        margin_row.setSpacing(6)
        margin_row.addWidget(QLabel("靠边"))
        margin_row.addWidget(self.near_spin, 1)
        margin_row.addWidget(QLabel("对向"))
        margin_row.addWidget(self.far_spin, 1)
        base_grid.addWidget(QLabel("水平边距"), 2, 0)
        base_grid.addLayout(margin_row, 2, 1, 1, 3)

        self.chk_with_trans = MiuixCheckBox("配置翻译套组")
        self.chk_with_trans.setChecked(False)
        base_grid.addWidget(self.chk_with_trans, 3, 0, 1, 4)

        self.single_align_box = QWidget()
        ag_grid = QGridLayout(self.single_align_box)
        ag_grid.setContentsMargins(0, 2, 0, 0)
        ag_grid.setSpacing(4)
        self._align_group = QButtonGroup(self)
        self._align_group.setExclusive(True)
        for idx, (aval, alabel) in enumerate(_ALIGN_ROWS):
            btn = QPushButton(alabel)
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.setChecked(aval == self._single_align)
            btn.setStyleSheet(
                "QPushButton { background:#F5F7FA; border:1px solid #E1E5ED; border-radius:7px;"
                " font-size:11.5px; color:#2C3340; }"
                "QPushButton:checked { background:#3482FF; border-color:#3482FF; color:#FFFFFF; }")
            self._align_group.addButton(btn, aval)
            ag_grid.addWidget(btn, idx // 3, idx % 3)
        self._align_group.idClicked.connect(self._on_single_align_clicked)
        self.single_align_box.hide()
        base_grid.addWidget(self.single_align_box, 4, 0, 1, 4)

        base_grid.setColumnStretch(1, 3)
        base_grid.setColumnStretch(3, 3)
        base_card.v.addLayout(base_grid)
        left_col.addWidget(base_card)

        # 套组排版
        set_card = Card()
        set_card.v.setContentsMargins(14, 10, 14, 12)
        set_card.v.setSpacing(10)

        set_head = QHBoxLayout()
        set_head.setSpacing(8)
        self.set_seg = Segmented([_TRANS_OFF, _TRANS_ON], _TRANS_OFF)
        self.set_seg.changed.connect(self._on_set_switched)
        set_head.addWidget(self.set_seg)
        set_head.addStretch(1)
        set_card.v.addLayout(set_head)

        self.set_stack = QStackedWidget()
        set_card.v.addWidget(self.set_stack, 1)

        # 无翻译
        page_nt = QWidget()
        nt_grid = QGridLayout(page_nt)
        nt_grid.setContentsMargins(0, 4, 0, 0)
        nt_grid.setHorizontalSpacing(10)
        nt_grid.setVerticalSpacing(10)
        self.size_main_nt_spin = MiuixSpinBox()
        self.size_main_nt_spin.setRange(12, 240)
        self.size_main_nt_spin.setValue(max(def_main_size, 125))
        self.size_main_nt_spin.setSuffix(" pt")
        self.mv1_nt_spin = MiuixSpinBox()
        self.mv1_nt_spin.setRange(0, 1000)
        self.mv1_nt_spin.setSingleStep(5)
        self.mv1_nt_spin.setValue(220)
        self.lbl_mv2_nt = QLabel("第2行离底")
        self.mv2_nt_spin = MiuixSpinBox()
        self.mv2_nt_spin.setRange(0, 1000)
        self.mv2_nt_spin.setSingleStep(5)
        self.mv2_nt_spin.setValue(40)
        nt_grid.addWidget(QLabel("主词字号"), 0, 0)
        nt_grid.addWidget(self.size_main_nt_spin, 0, 1)
        nt_grid.addWidget(QLabel("第1行离底"), 1, 0)
        nt_grid.addWidget(self.mv1_nt_spin, 1, 1)
        nt_grid.addWidget(self.lbl_mv2_nt, 1, 2)
        nt_grid.addWidget(self.mv2_nt_spin, 1, 3)
        nt_grid.setRowStretch(2, 1)
        nt_grid.setColumnStretch(1, 1)
        nt_grid.setColumnStretch(3, 1)
        self.set_stack.addWidget(page_nt)

        # 有翻译
        page_tr = QWidget()
        tr_grid = QGridLayout(page_tr)
        tr_grid.setContentsMargins(0, 4, 0, 0)
        tr_grid.setHorizontalSpacing(10)
        tr_grid.setVerticalSpacing(8)
        self.size_main_spin = MiuixSpinBox()
        self.size_main_spin.setRange(12, 240)
        self.size_main_spin.setValue(def_main_size)
        self.size_main_spin.setSuffix(" pt")
        self.size_trans_spin = MiuixSpinBox()
        self.size_trans_spin.setRange(10, 180)
        self.size_trans_spin.setValue(def_trans_size)
        self.size_trans_spin.setSuffix(" pt")
        self.font_trans_combo = self._make_font_combo(fonts, def_trans_font)

        self.mv1_spin = MiuixSpinBox()
        self.mv1_spin.setRange(0, 1000)
        self.mv1_spin.setSingleStep(5)
        self.mv1_spin.setValue(285)
        self.mv1_trans_spin = MiuixSpinBox()
        self.mv1_trans_spin.setRange(0, 1000)
        self.mv1_trans_spin.setSingleStep(5)
        self.mv1_trans_spin.setValue(230)

        self.lbl_mv2 = QLabel("第2行原词离底")
        self.mv2_spin = MiuixSpinBox()
        self.mv2_spin.setRange(0, 1000)
        self.mv2_spin.setSingleStep(5)
        self.mv2_spin.setValue(40)
        self.lbl_mv2_trans = QLabel("第2行翻译离底")
        self.mv2_trans_spin = MiuixSpinBox()
        self.mv2_trans_spin.setRange(0, 1000)
        self.mv2_trans_spin.setSingleStep(5)
        self.mv2_trans_spin.setValue(170)

        tr_grid.addWidget(QLabel("主词字号"), 0, 0)
        tr_grid.addWidget(self.size_main_spin, 0, 1)
        tr_grid.addWidget(QLabel("翻译字号"), 0, 2)
        tr_grid.addWidget(self.size_trans_spin, 0, 3)
        tr_grid.addWidget(QLabel("翻译字体"), 1, 0)
        tr_grid.addWidget(self.font_trans_combo, 1, 1, 1, 3)
        tr_grid.addWidget(QLabel("第1行原词离底"), 2, 0)
        tr_grid.addWidget(self.mv1_spin, 2, 1)
        tr_grid.addWidget(QLabel("第1行翻译离底"), 2, 2)
        tr_grid.addWidget(self.mv1_trans_spin, 2, 3)
        tr_grid.addWidget(self.lbl_mv2, 3, 0)
        tr_grid.addWidget(self.mv2_spin, 3, 1)
        tr_grid.addWidget(self.lbl_mv2_trans, 3, 2)
        tr_grid.addWidget(self.mv2_trans_spin, 3, 3)
        tr_grid.setColumnStretch(1, 1)
        tr_grid.setColumnStretch(3, 1)
        self.set_stack.addWidget(page_tr)

        left_col.addWidget(set_card, 1)
        split.addLayout(left_col, 5)

        # 预览
        right_card = Card()
        right_card.setMinimumWidth(430)
        right_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        right_card.v.setContentsMargins(14, 12, 14, 12)
        right_card.v.setSpacing(8)

        preview_bar = QHBoxLayout()
        preview_bar.setSpacing(8)
        self.preview_title_lbl = QLabel("实时预览 · 无翻译 · 1920×1080 60fps")
        self.preview_title_lbl.setStyleSheet("color:#1E2430; font-size:13px; font-weight:600;")
        preview_bar.addWidget(self.preview_title_lbl)
        preview_bar.addStretch(1)
        right_card.v.addLayout(preview_bar)

        self.preview_canvas = _LayoutPreviewCanvas()
        self.preview_canvas.playbackFailed.connect(self._on_preview_playback_failed)
        self.preview_canvas.doubleClicked.connect(self._open_preview_viewer)
        right_card.v.addWidget(self.preview_canvas)

        # 测试文本
        test_head = QHBoxLayout()
        test_head.setSpacing(8)
        test_title = QLabel("测试文本")
        test_title.setStyleSheet("color:#1E2430; font-size:13px; font-weight:600;")
        test_head.addWidget(test_title)
        test_head.addStretch(1)
        self.btn_apply_preview = button("应用修改", "Primary")
        self.btn_apply_preview.clicked.connect(self._apply_preview_changes)
        test_head.addWidget(self.btn_apply_preview)
        right_card.v.addLayout(test_head)

        self.test_main1 = QLineEdit(DEFAULT_TEST_MAIN_1)
        self.test_main2 = QLineEdit(DEFAULT_TEST_MAIN_2)
        self.test_trans1 = QLineEdit(DEFAULT_TEST_TRANS_1)
        self.test_trans2 = QLineEdit(DEFAULT_TEST_TRANS_2)
        for w in (self.test_main1, self.test_main2, self.test_trans1, self.test_trans2):
            w.setClearButtonEnabled(True)
            w.setCursorPosition(0)
        self.test_main1.setPlaceholderText("第 1 行原词")
        self.test_main2.setPlaceholderText("第 2 行原词")
        self.test_trans1.setPlaceholderText("第 1 行翻译")
        self.test_trans2.setPlaceholderText("第 2 行翻译")
        self.lbl_test_main1 = QLabel("原词 1")
        self.lbl_test_main2 = QLabel("原词 2")
        self.lbl_test_trans1 = QLabel("翻译 1")
        self.lbl_test_trans2 = QLabel("翻译 2")
        test_grid = QGridLayout()
        test_grid.setContentsMargins(0, 0, 0, 0)
        test_grid.setHorizontalSpacing(8)
        test_grid.setVerticalSpacing(6)
        test_grid.addWidget(self.lbl_test_main1, 0, 0)
        test_grid.addWidget(self.test_main1, 0, 1)
        test_grid.addWidget(self.lbl_test_main2, 1, 0)
        test_grid.addWidget(self.test_main2, 1, 1)
        test_grid.addWidget(self.lbl_test_trans1, 2, 0)
        test_grid.addWidget(self.test_trans1, 2, 1)
        test_grid.addWidget(self.lbl_test_trans2, 3, 0)
        test_grid.addWidget(self.test_trans2, 3, 1)
        test_grid.setColumnStretch(1, 1)
        right_card.v.addLayout(test_grid)

        right_card.v.addStretch(1)
        split.addWidget(right_card, 4)

        self.body.addLayout(split, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        bottom.addStretch(1)
        btn_cancel = button("取消", "Ghost")
        self.btn_ok = button("保存整组" if self._edit_group else "创建样式", "Primary")
        self.btn_ok.setDefault(True)
        btn_cancel.clicked.connect(self._on_cancel)
        self.btn_ok.clicked.connect(self._on_accept)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(self.btn_ok)
        self.body.addLayout(bottom)

        self.chk_with_trans.toggled.connect(self._on_trans_toggled)

        if self._edit_group is not None:
            self._apply_edit_group(self._edit_group)
        else:
            self._on_mode_changed(_MODE_DUAL)
        self._displayed_group = self._selected_group()
        self.preview_canvas.set_styles(
            self._styles_for_group(self._build_draft_styles(), self._displayed_group))
        self._refresh_preview_display()

    def _apply_edit_group(self, grp: dict) -> None:
        mode = "single" if grp.get("mode") == "single" else "dual"
        main_names = [str(s or "").strip() for s in (grp.get("styles") or []) if str(s or "").strip()]
        nt_names = [str(s or "").strip() for s in (grp.get("no_trans_styles") or []) if str(s or "").strip()]
        smap = grp.get("style_map") or {}

        n1 = main_names[0] if len(main_names) >= 1 else "K1"
        n2 = main_names[1] if len(main_names) >= 2 else (f"{n1}_2")
        own_names = (
            set(main_names)
            | set(nt_names)
            | {f"{s}无翻译" for s in main_names}
            | {f"{s}翻译" for s in main_names}
        )
        self._existing -= own_names

        self.name1_edit.setText(n1)
        self.name2_edit.setText(n2)

        st1 = smap.get(n1) or {}
        st2 = smap.get(n2) or {}
        nt1 = smap.get(nt_names[0]) if len(nt_names) >= 1 else None
        nt2 = smap.get(nt_names[1]) if len(nt_names) >= 2 else None
        tr1 = smap.get(f"{n1}翻译")
        tr2 = smap.get(f"{n2}翻译")

        if st1:
            fb_main, _fb_trans = style_lib.resolve_default_fonts()
            self.font_main_combo.setCurrentText(str(st1.get("Fontname") or fb_main))
            self.size_main_spin.setValue(_to_int(st1.get("Fontsize"), 100))
            self.mv1_spin.setValue(_to_int(st1.get("MarginV"), 285))
            ml = _to_int(st1.get("MarginL"), 340)
            mr = _to_int(st1.get("MarginR"), 30)
            self.near_spin.setValue(max(ml, mr))
            self.far_spin.setValue(min(ml, mr))
            if mode == "single":
                self._single_align = _to_int(st1.get("Alignment"), 2)
                btn = self._align_group.button(self._single_align)
                if btn is not None:
                    btn.setChecked(True)
        if st2:
            self.mv2_spin.setValue(_to_int(st2.get("MarginV"), 40))

        if nt1:
            self.size_main_nt_spin.setValue(_to_int(nt1.get("Fontsize"), 125))
            self.mv1_nt_spin.setValue(_to_int(nt1.get("MarginV"), 220))
        elif st1:
            self.size_main_nt_spin.setValue(_to_int(st1.get("Fontsize"), 125))
            self.mv1_nt_spin.setValue(_to_int(st1.get("MarginV"), 220))
        if nt2:
            self.mv2_nt_spin.setValue(_to_int(nt2.get("MarginV"), 40))
        elif st2:
            self.mv2_nt_spin.setValue(_to_int(st2.get("MarginV"), 40))

        has_trans_set = bool(tr1 or tr2 or nt1 or nt2)
        if tr1:
            _fb_main, fb_trans = style_lib.resolve_default_fonts()
            self.font_trans_combo.setCurrentText(str(tr1.get("Fontname") or fb_trans))
            self.size_trans_spin.setValue(_to_int(tr1.get("Fontsize"), 62))
            self.mv1_trans_spin.setValue(_to_int(tr1.get("MarginV"), 230))
        if tr2:
            self.mv2_trans_spin.setValue(_to_int(tr2.get("MarginV"), 170))

        self.mode_seg.set_current(_MODE_SINGLE if mode == "single" else _MODE_DUAL, emit=False)
        self.chk_with_trans.setChecked(has_trans_set)
        self._on_mode_changed(self.mode_seg.current())

    @staticmethod
    def _make_font_combo(fonts: list[str], current: str) -> MiuixComboBox:
        combo = MiuixComboBox()
        combo.setEditable(True)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(10)
        combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        combo.setMinimumWidth(175)
        if current and current not in fonts:
            combo.addItem(current)
        combo.addItems(fonts)
        combo.setCurrentText(current)
        if combo.lineEdit() is not None:
            combo.lineEdit().setCursorPosition(0)
            combo.activated.connect(
                lambda _i, c=combo: QTimer.singleShot(
                    0, c, lambda: c.lineEdit().setCursorPosition(0) if c.lineEdit() else None))
        return combo

    def _is_pair_mode(self) -> bool:
        return self.mode_seg.current() == _MODE_DUAL

    def _selected_group(self) -> str:
        if (self.chk_with_trans.isChecked()
                and self.set_seg.current() == _TRANS_ON):
            return _GROUP_WITH_TRANS
        return _GROUP_NO_TRANS

    @staticmethod
    def _group_label(group: str) -> str:
        return _GROUP_LABELS.get(group, _TRANS_OFF)

    @staticmethod
    def _styles_for_group(styles: list[dict], group: str) -> list[dict]:
        if group == _GROUP_WITH_TRANS:
            return [st for st in styles
                    if not str(st.get("Name") or "").endswith("无翻译")]
        no_trans = [st for st in styles
                    if str(st.get("Name") or "").endswith("无翻译")]
        return no_trans or [st for st in styles
                            if not str(st.get("Name") or "").endswith("翻译")]

    def _on_mode_changed(self, _value: str) -> None:
        is_pair = self._is_pair_mode()
        self.lbl_name1.setText("第1行 左下" if is_pair else "样式名称")
        self.lbl_name2.setVisible(is_pair)
        self.name2_edit.setVisible(is_pair)
        self.single_align_box.setVisible(not is_pair)
        self.lbl_mv2_nt.setVisible(is_pair)
        self.mv2_nt_spin.setVisible(is_pair)
        self.lbl_mv2.setVisible(is_pair)
        self.mv2_spin.setVisible(is_pair)
        self.lbl_mv2_trans.setVisible(is_pair)
        self.mv2_trans_spin.setVisible(is_pair)
        self._sync_translation_controls()

    def _sync_translation_controls(self) -> None:
        checked = self.chk_with_trans.isChecked()
        self.set_seg.setVisible(checked)
        if checked:
            current = _TRANS_ON if self.set_seg.current() == _TRANS_ON else _TRANS_OFF
            self.set_stack.setCurrentIndex(1 if current == _TRANS_ON else 0)
        else:
            self.set_stack.setCurrentIndex(0)
        self._sync_test_fields()

    def _on_trans_toggled(self, checked: bool) -> None:
        self.set_seg.set_current(_TRANS_ON if checked else _TRANS_OFF, emit=False)
        self._sync_translation_controls()
        if self.isVisible():
            self._displayed_group = self._selected_group()
            self._maybe_load_group(self._displayed_group)
            self._refresh_preview_display()

    def _on_set_switched(self, value: str) -> None:
        self.set_stack.setCurrentIndex(1 if value == _TRANS_ON else 0)
        self._sync_test_fields()
        self._displayed_group = (
            _GROUP_WITH_TRANS if value == _TRANS_ON else _GROUP_NO_TRANS)
        self._maybe_load_group(self._displayed_group)
        self._refresh_preview_display()

    def _on_single_align_clicked(self, align_id: int) -> None:
        self._single_align = int(align_id)

    def _build_draft_styles(self) -> list[dict]:
        n1 = self.name1_edit.text().strip() or "新样式1"
        n2 = self.name2_edit.text().strip() or "新样式2"
        if n2 == n1:
            n2 = f"{n1}_2"
        return style_lib.build_style_group(
            mode="pair" if self._is_pair_mode() else "single",
            name1=n1,
            name2=n2,
            font_main=self.font_main_combo.currentText().strip() or "Zen Maru Gothic Black",
            size_main=self.size_main_spin.value(),
            size_main_no_trans=self.size_main_nt_spin.value(),
            with_trans=self.chk_with_trans.isChecked(),
            font_trans=self.font_trans_combo.currentText().strip() or "Maruko Gothic CJKsc Medium",
            size_trans=self.size_trans_spin.value(),
            align_single=self._single_align,
            near_margin=self.near_spin.value(),
            far_margin=self.far_spin.value(),
            margin_v1_no_trans=self.mv1_nt_spin.value(),
            margin_v2_no_trans=self.mv2_nt_spin.value(),
            margin_v1=self.mv1_spin.value(),
            margin_v1_trans=self.mv1_trans_spin.value(),
            margin_v2=self.mv2_spin.value(),
            margin_v2_trans=self.mv2_trans_spin.value(),
            base_main=self._base_main,
            base_trans=self._base_trans,
        )

    def _sync_test_fields(self) -> None:
        """显示当前模式对应的测试文本输入框。"""
        is_pair = self._is_pair_mode()
        show_trans = (self.chk_with_trans.isChecked()
                      and self.set_seg.current() == _TRANS_ON)
        self.lbl_test_main2.setVisible(is_pair)
        self.test_main2.setVisible(is_pair)
        self.lbl_test_trans1.setVisible(show_trans)
        self.test_trans1.setVisible(show_trans)
        self.lbl_test_trans2.setVisible(show_trans and is_pair)
        self.test_trans2.setVisible(show_trans and is_pair)

    def _preview_texts(self) -> dict:
        return {
            "main1": self.test_main1.text(),
            "main2": self.test_main2.text(),
            "trans1": self.test_trans1.text(),
            "trans2": self.test_trans2.text(),
        }

    def _apply_preview_changes(self) -> None:
        """按当前表单同时渲染有翻译和无翻译组。"""
        self._preview_seq += 1
        seq = self._preview_seq
        self._cancel_preview_workers()
        draft = self._build_draft_styles()
        texts = self._preview_texts()
        targets = [_GROUP_NO_TRANS]
        if self.chk_with_trans.isChecked():
            targets.append(_GROUP_WITH_TRANS)
        self._pending_groups = set(targets)
        self._ready_groups.clear()
        self._errors.clear()
        self._displayed_group = self._selected_group()
        self.preview_canvas.set_styles(
            self._styles_for_group(draft, self._displayed_group))
        self._refresh_preview_display()

        obsolete = [g for g in self._videos if g not in targets]
        for group in obsolete:
            path = self._videos.pop(group, None)
            self._statuses.pop(group, None)
            if path is not None and path != self._displayed_video_path:
                self._remove_preview_file(path)

        encoder = _preview_encoder()
        single = not self._is_pair_mode()
        jobs: list[_RealPreviewWorker] = []
        for group in targets:
            worker = self._create_group_worker(
                group, seq, draft, texts, encoder, single)
            self._workers[group] = worker
            jobs.append(worker)
        for worker in jobs:
            worker.start()

    def _create_group_worker(self, group: str, seq: int, draft: list[dict],
                             texts: dict, encoder: str,
                             single: bool) -> _RealPreviewWorker:
        video_path = self._ensure_preview_dir() / f"preview_{seq}_{group}.mp4"
        worker = _RealPreviewWorker(
            seq, draft,
            preview_with_trans=(group == _GROUP_WITH_TRANS),
            single_mode=single,
            test_texts=texts,
            template_path=self._template_path,
            translation_speed=self._translation_speed,
            video_path=video_path,
            encoder=encoder,
            parent=self,
        )
        worker.rendered.connect(
            lambda s, r, m, g=group, w=worker:
                self._on_preview_rendered(g, s, r, m, w))
        worker.finished.connect(worker.deleteLater)
        return worker

    def _maybe_load_group(self, group: str) -> None:
        """切到还没有结果的组时补一轮渲染，不影响已有结果。"""
        if not self.isVisible() or not self._initial_preview_started:
            return
        if group in self._pending_groups or self._errors.get(group):
            return
        if self._videos.get(group) is not None:
            return
        if group == _GROUP_WITH_TRANS and not self.chk_with_trans.isChecked():
            return
        draft = self._build_draft_styles()
        self.preview_canvas.set_styles(self._styles_for_group(draft, group))
        worker = self._create_group_worker(
            group, self._preview_seq, draft, self._preview_texts(),
            _preview_encoder(), not self._is_pair_mode())
        self._workers[group] = worker
        self._pending_groups.add(group)
        worker.start()

    def _ensure_preview_dir(self) -> Path:
        if self._preview_dir is None:
            self._preview_dir = Path(tempfile.mkdtemp(prefix="hanakara_style_"))
        return self._preview_dir

    @staticmethod
    def _remove_preview_file(path: Path | None) -> None:
        if path is None:
            return
        _unlink_preview_file(path)

    def _discard_preview_result(self, result: object) -> None:
        if isinstance(result, dict):
            video = str(result.get("video") or "")
            if video:
                self._remove_preview_file(Path(video))

    def _cleanup_preview_files(self) -> None:
        self.preview_canvas.clear_video()
        self._displayed_video_path = None
        self._videos.clear()
        self._statuses.clear()
        self._ready_groups.clear()
        self._pending_groups.clear()
        self._errors.clear()
        directory = self._preview_dir
        self._preview_dir = None
        if directory is not None:
            _remove_preview_dir(directory)

    def _refresh_preview_display(self) -> None:
        group = self._displayed_group
        label = self._group_label(group)
        pending = group in self._pending_groups
        error = self._errors.get(group, "")
        ready = group in self._ready_groups and not pending and not error
        video = self._videos.get(group)
        if video is not None and not video.is_file():
            video = None
            if ready:
                ready = False
                error = "预览文件不存在"
        if pending:
            title = f"实时预览 · {label} · 渲染中…"
            tip = ""
        elif error:
            title = f"实时预览 · {label} · 渲染失败"
            tip = error
        elif ready and video is not None:
            title = f"实时预览 · {label} · 1920×1080 60fps"
            tip = self._statuses.get(group, "")
        elif video is not None:
            title = f"实时预览 · {label} · 尚未应用"
            tip = self._statuses.get(group, "")
        else:
            title = f"实时预览 · {label} · 尚未生成"
            tip = "点击应用修改后生成预览"
        self.preview_title_lbl.setText(title)
        self.preview_title_lbl.setToolTip(tip)
        if video is not None:
            if self._displayed_video_path != video:
                self.preview_canvas.set_video(video)
                self._displayed_video_path = video
        elif self._displayed_video_path is not None:
            self.preview_canvas.clear_video()
            self._displayed_video_path = None
        self.preview_canvas.setToolTip(
            "双击打开独立预览" if ready and video is not None
            else "完整预览生成后可双击")

    def _can_open_preview_viewer(self) -> bool:
        group = self._displayed_group
        video = self._videos.get(group)
        return (group in self._ready_groups
                and group not in self._pending_groups
                and group not in self._errors
                and video is not None and video.is_file())

    def _on_preview_rendered(self, group: str, seq: int, result: object,
                             status: str, worker=None) -> None:
        if worker is not None and self._workers.get(group) is worker:
            self._workers.pop(group, None)
        if seq != self._preview_seq or group not in self._pending_groups:
            self._discard_preview_result(result)
            return
        self._pending_groups.discard(group)
        video = ""
        if isinstance(result, dict):
            video = str(result.get("video") or "")
        video_file = Path(video) if video else None
        if video_file is not None and video_file.is_file():
            old = self._videos.get(group)
            self._videos[group] = video_file
            self._statuses[group] = status
            self._errors.pop(group, None)
            self._ready_groups.add(group)
            if group == self._displayed_group:
                self._refresh_preview_display()
            if (old is not None and old != video_file
                    and old != self._displayed_video_path):
                self._remove_preview_file(old)
        else:
            if video_file is not None:
                self._remove_preview_file(video_file)
            self._statuses.pop(group, None)
            self._ready_groups.discard(group)
            self._errors[group] = status or "渲染失败"
            if group == self._displayed_group:
                self._refresh_preview_display()

    def _on_preview_playback_failed(self, message: str) -> None:
        label = self._group_label(self._displayed_group)
        self.preview_title_lbl.setText(f"实时预览 · {label} · 预览不可用")
        self.preview_title_lbl.setToolTip(message)

    def _open_preview_viewer(self) -> None:
        if not _HAS_MULTIMEDIA or not self._can_open_preview_viewer():
            return
        video = self._videos.get(self._displayed_group)
        if video is None:
            return
        self.preview_canvas.stop_playback()
        viewer = _PreviewViewerDialog(self, video)
        try:
            viewer.exec()
        finally:
            viewer.deleteLater()
            self.preview_canvas.resume_playback()

    def _cancel_preview_workers(self) -> None:
        workers = list(self._workers.values())
        self._workers.clear()
        self._pending_groups.clear()
        for worker in workers:
            if not worker.isRunning():
                continue
            worker.cancel()
            if not worker.wait(2500):
                try:
                    worker.rendered.disconnect()
                except (RuntimeError, TypeError):
                    pass
                worker.setParent(None)
                _DETACHED_WORKERS.append(worker)
                worker.finished.connect(lambda w=worker: _forget_worker(w))
                if not worker.isRunning():
                    _forget_worker(worker)

    def _stop_preview_worker(self) -> None:
        self._preview_seq += 1
        self._cancel_preview_workers()
        self._cleanup_preview_files()

    def _on_cancel(self) -> None:
        self.reject()

    def reject(self) -> None:  # noqa: N802
        self._stop_preview_worker()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_preview_worker()
        super().closeEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._initial_preview_started:
            self._initial_preview_started = True
            self._apply_preview_changes()

    def _on_accept(self) -> None:
        n1 = self.name1_edit.text().strip()
        n2 = self.name2_edit.text().strip()
        is_pair = self._is_pair_mode()
        names_to_check = [n1, n2] if is_pair else [n1]
        for nm in names_to_check:
            if not nm:
                dialogs.show_warning(self, "新建样式", "样式名称不能为空")
                return
            if "," in nm or "\n" in nm or "\r" in nm:
                dialogs.show_warning(self, "新建样式", "样式名称不能包含英文逗号或换行符")
                return
            if style_lib.is_functional_style(nm):
                dialogs.show_warning(self, "新建样式", f"「{nm}」为系统功能性样式保留名称，请换一个名称")
                return
        if is_pair and n1 == n2:
            dialogs.show_warning(self, "新建样式", "双行交错模式下第 1 行和第 2 行样式名称不能相同")
            return
        self._result_styles = self._build_draft_styles()
        conflicts = [st["Name"] for st in self._result_styles if st["Name"] in self._existing]
        if conflicts:
            ok = dialogs.ask_confirm(
                self, "覆盖已有样式",
                "以下样式已存在：" + "、".join(conflicts) + "\n\n是否覆盖？",
                ok_text="覆盖", cancel_text="取消",
            )
            if not ok:
                return
        self._stop_preview_worker()
        self.accept()

    def result_styles(self) -> list[dict]:
        return list(self._result_styles)

    def binding_track(self) -> str | None:
        return None
