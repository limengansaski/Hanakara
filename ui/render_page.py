"""⑥ 压制导出页面，按用户草图排版。

版面：
  左列：压制视频轨 → 处理音频轨，多选并保留此音轨 → 输出文件 → 视频源/名称/标签
  中列：输出预览，含视频、单独音轨文件、Video/Audio 参数、状态与进度条
  右列：输出日志，记录每个步骤的实时进展
  底部：状态、进度、取消、打开工程目录、开始压制
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QStandardItemModel
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QProgressBar, QScrollArea, QVBoxLayout, QWidget,
)

from core import projects, render, separate, settings
from .miuix import (
    IconLabel, MiuixCheckBox, MiuixComboBox, MiuixRadioButton, MiuixSpinBox,
)
from .theme import C
from .widgets import Card, Chip, button

ENCODERS = [("NVENC", "nvenc"), ("AMD AMF", "amf"), ("CPU", "cpu")]
CODECS = [("AV1", "av1"), ("H.265 (HEVC)", "hevc"), ("H.264", "h264")]
PRESETS = [("质量优先", "quality"), ("均衡", "default"), ("速度优先", "performance")]
DEPTHS = [("8 bit", 8), ("10 bit", 10)]
AUDIO_FORMATS = [("复制", "copy"), ("自定义", "wav"), ("导入文件", "import")]
AUDIO_CODECS = [
    ("WAV", "wav"), ("FLAC", "flac"), ("ALAC", "alac"),
    ("AAC", "aac"), ("Opus", "opus"), ("MP3", "mp3"),
]
AUDIO_DEPTHS = [("16 bits", 16), ("24 bits", 24), ("32 bits", 32)]
AUDIO_RATES = [
    ("44100 Hz", 44100), ("48000 Hz", 48000),
    ("88200 Hz", 88200), ("96000 Hz", 96000), ("192000 Hz", 192000),
]
TAGS = list(settings.DEFAULT_EXPORT_TAGS)
TRACKS = {
    "orig": ("原唱 on vocal", "原唱", "视频音轨"),
    "inst": ("伴奏 off vocal", "伴奏", "分离伴奏"),
}
LANG = {"orig": "on vocal", "inst": "off vocal"}

_BAR_QSS = """
QProgressBar { background:#EAF0FB; border:none; border-radius:2px; }
QProgressBar::chunk { background:#3482FF; border-radius:2px; }
"""


class TagChip(Chip):
    """可点选的标签，点击后填入视频名称的方括号。"""

    clicked = Signal(str)

    def __init__(self, text: str):
        super().__init__(text, "normal")
        self.tag = text
        self.setCursor(Qt.PointingHandCursor)
        self.set_selected(False)

    def set_selected(self, on: bool) -> None:
        self._selected = bool(on)
        self.set_variant("strong" if on else "normal")
        self.setText(("● " if on else "") + self.tag)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.tag)
        super().mousePressEvent(event)


class SeparationJob(QThread):
    progressed = Signal(int, str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, project: dict, parent=None):
        super().__init__(parent)
        self.project = project
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            meta = separate.ensure(
                self.project,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                log=lambda line: None,
                cancelled=lambda: self._cancel)
            self.done.emit(meta)
        except separate.Cancelled:
            self.failed.emit("已取消")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class RenderJob(QThread):
    progressed = Signal(int, str)
    logged = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, project: dict, workdir: Path, params: dict, parent=None):
        super().__init__(parent)
        self.project = project
        self.workdir = workdir
        self.params = params
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            result = render.encode(
                self.project, self.workdir, self.params,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                log=self.logged.emit,
                cancelled=lambda: self._cancel)
            self.done.emit(result)
        except render.Cancelled:
            self.failed.emit("已取消")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class RenderPage(QWidget):
    notified = Signal(str)
    finished = Signal(dict)
    sepProgress = Signal(int, str)
    sepDone = Signal(dict)
    sepFailed = Signal(str)
    manageTagsRequested = Signal()

    def __init__(self):
        super().__init__()
        self.project: dict | None = None
        self.tool: dict = {}
        self.sep_job: SeparationJob | None = None
        self.render_job: RenderJob | None = None
        self._sep_state = "unavailable"
        self._sep_reason = ""
        self._sep_size = 0
        self._sep_auto_failed = False
        self._render_result: dict | None = None
        self._available_tags: list[str] = settings.load_export_tags()
        self._tags: list[str] = settings.load_default_export_tags()
        self._running = False
        self._render_phase = "idle"   # idle / encoding / muxing / done / failed
        self._preview_rows: list[dict] = []
        self._sep_logged: set[int] = set()
        self.tracks: dict[str, dict] = {}
        self._build()
        self._apply_render_defaults()
        self.refresh_toolchain()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(10)
        body.addWidget(self._build_left_card(), 6)
        right_col = QVBoxLayout()
        right_col.setSpacing(10)
        self.preview_card = self._build_preview_card()
        self.log_card = self._build_log_card()
        right_col.addWidget(self.preview_card, 5)
        right_col.addWidget(self.log_card, 5)
        body.addLayout(right_col, 5)
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        self.status_hint = QLabel("准备中…")
        self.status_hint.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        bottom.addWidget(self.status_hint, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setFixedWidth(200)
        self.progress.hide()
        bottom.addWidget(self.progress)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_cancel.hide()
        self.btn_open_dir = button("打开工程目录", "Ghost", icon="folder")
        self.btn_run = button("开始压制", "Primary", icon="play")
        bottom.addWidget(self.btn_cancel)
        bottom.addWidget(self.btn_open_dir)
        bottom.addWidget(self.btn_run)
        root.addLayout(bottom)

        self.btn_run.clicked.connect(self._run)
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_open_dir.clicked.connect(self._open_folder)
        self._on_rate_mode(True)
        self._update_audio_controls()

    @staticmethod
    def _field(text: str, icon: str | None = None) -> QWidget:
        if not icon:
            lab = QLabel(text)
            lab.setObjectName("FieldLabel")
            return lab
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(IconLabel(icon, 16, "#7C8492"))
        lab = QLabel(text)
        lab.setObjectName("FieldLabel")
        row.addWidget(lab)
        row.addStretch(1)
        return box

    @staticmethod
    def _section(text: str, icon: str) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(7)
        row.addWidget(IconLabel(icon, 19, C["accent"]))
        lab = QLabel(text)
        lab.setStyleSheet("font-size:14.5px; font-weight:600; color:#1E2430;")
        row.addWidget(lab)
        row.addStretch(1)
        return box

    def _combo(self, items: list[tuple[str, object]], width: int = 150) -> MiuixComboBox:
        box = MiuixComboBox()
        for label, value in items:
            box.addItem(label, value)
        box.setFixedWidth(width)
        return box

    # ------------------------------------------------------------ 左列
    def _build_left_card(self) -> Card:
        card = Card()
        card.v.setSpacing(8)

        # ---------------- 压制视频轨
        card.v.addWidget(self._section("压制视频轨", "video"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        self.cmb_encoder = self._combo(ENCODERS, 180)
        self.cmb_codec = self._combo(CODECS, 122)
        self.cmb_depth = self._combo(DEPTHS, 88)
        self.cmb_preset = self._combo(PRESETS, 116)

        self.spin_bitrate = MiuixSpinBox()
        self.spin_bitrate.setRange(100, 40000)
        self.spin_bitrate.setSingleStep(100)
        self.spin_bitrate.setValue(800)
        self.spin_bitrate.setSuffix(" kbps")
        self.spin_bitrate.setFixedWidth(128)
        self.spin_vbr_quality = MiuixSpinBox()
        self.spin_vbr_quality.setRange(0, 63)
        self.spin_vbr_quality.setSpecialValueText("自动")
        self.spin_vbr_quality.setFixedWidth(96)
        self.spin_cbr_bitrate = MiuixSpinBox()
        self.spin_cbr_bitrate.setRange(100, 60000)
        self.spin_cbr_bitrate.setSingleStep(500)
        self.spin_cbr_bitrate.setValue(1500)
        self.spin_cbr_bitrate.setSuffix(" kbps")
        self.spin_cbr_bitrate.setFixedWidth(128)

        grid.addWidget(self._field("编码器"), 0, 0)
        grid.addWidget(self.cmb_encoder, 0, 1)
        grid.addWidget(self._field("输出编码"), 0, 2)
        grid.addWidget(self.cmb_codec, 0, 3)
        grid.addWidget(self._field("位深"), 0, 4)
        grid.addWidget(self.cmb_depth, 0, 5)
        grid.addWidget(self._field("质量预设"), 0, 6)
        grid.addWidget(self.cmb_preset, 0, 7)

        self.radio_vbr = MiuixRadioButton("VBR")
        self.radio_cbr = MiuixRadioButton("CBR")
        self.rate_group = QButtonGroup(self)
        self.rate_group.setExclusive(True)
        self.rate_group.addButton(self.radio_vbr)
        self.rate_group.addButton(self.radio_cbr)
        self.radio_vbr.setChecked(True)
        grid.addWidget(self._field("编码模式"), 1, 0)
        vbr_row = QHBoxLayout()
        vbr_row.setSpacing(8)
        vbr_row.addWidget(self.radio_vbr)
        vbr_row.addWidget(self._field("码率"))
        vbr_row.addWidget(self.spin_bitrate)
        self.lbl_vbr_quality = QLabel("VBR 质量")
        self.lbl_vbr_quality.setObjectName("FieldLabel")
        vbr_row.addWidget(self.lbl_vbr_quality)
        vbr_row.addWidget(self.spin_vbr_quality)
        vbr_row.addStretch(1)
        grid.addLayout(vbr_row, 1, 1, 1, 7)
        cbr_row = QHBoxLayout()
        cbr_row.setSpacing(8)
        cbr_row.addWidget(self.radio_cbr)
        cbr_row.addWidget(self._field("码率"))
        cbr_row.addWidget(self.spin_cbr_bitrate)
        cbr_row.addStretch(1)
        grid.addLayout(cbr_row, 2, 1, 1, 7)
        grid.setColumnStretch(7, 1)
        card.v.addLayout(grid)

        # ---------------- 处理音频轨
        card.v.addSpacing(4)
        card.v.addWidget(self._section("处理音频轨", "audio"))
        for kind in ("orig", "inst"):
            card.v.addWidget(self._build_track_row(kind))

        # ---------------- 输出文件
        card.v.addSpacing(4)
        card.v.addWidget(self._section("输出文件", "file"))
        self.chk_cover = MiuixCheckBox("同时导出封面")
        card.v.addWidget(self.chk_cover)
        self.btn_folder = button("打开项目文件夹", "Ghost", icon="folder")
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.btn_folder, 0, Qt.AlignLeft)
        folder_row.addStretch(1)
        card.v.addLayout(folder_row)

        # ---------------- 视频源 / 名称 / 标签
        card.v.addSpacing(4)
        self.line_source = QLineEdit()
        self.line_source.setReadOnly(True)
        self.line_source.setStyleSheet(
            "QLineEdit { background:#F7F8FA; border:none; border-radius:9px;"
            " padding:6px 10px; font-size:11.5px; color:#6E7480; }")
        self.line_source.setPlaceholderText("https://")
        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        src_row.addWidget(self._field("视频源", "source"))
        src_row.addWidget(self.line_source, 1)
        card.v.addLayout(src_row)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("【卡拉OK/中字】 歌名 - 歌手")
        self.name_edit.setStyleSheet(
            "QLineEdit { background:#F7F8FA; border:none; border-radius:9px;"
            " padding:7px 10px; font-size:12.5px; color:#1E2430; }")
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(self._field("视频名称", "name"))
        name_row.addWidget(self.name_edit, 1)
        card.v.addLayout(name_row)

        tag_row = QHBoxLayout()
        tag_row.setSpacing(6)
        tag_row.addWidget(self._field("标签快捷选入", "tag"))
        self.tag_chips_layout = QHBoxLayout()
        self.tag_chips_layout.setContentsMargins(0, 0, 0, 0)
        self.tag_chips_layout.setSpacing(6)
        tag_row.addLayout(self.tag_chips_layout)
        self.btn_manage_tags = button("管理", "Ghost")
        self.btn_manage_tags.setFixedHeight(24)
        self.btn_manage_tags.setToolTip("管理「标签快捷选入」列表与默认勾选")
        tag_row.addWidget(self.btn_manage_tags)
        tag_row.addStretch(1)
        self.tag_chips: dict[str, TagChip] = {}
        self._rebuild_tag_chips()
        card.v.addLayout(tag_row)
        card.v.addStretch(1)

        # 联动
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_manage_tags.clicked.connect(self.manageTagsRequested.emit)
        self.name_edit.textChanged.connect(self._on_name_changed)
        self.chk_cover.toggled.connect(lambda _on: self._refresh_preview())
        self.radio_vbr.toggled.connect(self._on_rate_mode)
        for combo in (self.cmb_encoder, self.cmb_codec, self.cmb_depth,
                      self.cmb_preset):
            combo.currentIndexChanged.connect(self._on_video_option)
        for spin in (self.spin_bitrate, self.spin_cbr_bitrate,
                     self.spin_vbr_quality):
            spin.valueChanged.connect(lambda _v=0: self._refresh_preview())
        return card

    def _build_track_row(self, kind: str) -> QWidget:
        label, _, _ = TRACKS[kind]
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 2, 0, 6)
        col.setSpacing(4)

        enabled = MiuixCheckBox(label)
        enabled.setChecked(True)
        keep = MiuixCheckBox("保留此音轨")
        keep.setChecked(True)
        fmt = self._combo(AUDIO_FORMATS, 110)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(enabled)
        head.addStretch(1)
        head.addWidget(self._field("输出格式"))
        head.addWidget(fmt)
        head.addSpacing(4)
        head.addWidget(keep)
        col.addLayout(head)

        info = QLabel("视频音轨：—")
        info.setContentsMargins(24, 0, 0, 0)
        info.setStyleSheet(f"color:{C['faint']}; font-size:10.5px;")
        col.addWidget(info)

        params = QWidget()
        prow = QHBoxLayout(params)
        prow.setContentsMargins(24, 0, 0, 0)
        prow.setSpacing(6)
        codec = self._combo(AUDIO_CODECS, 88)
        depth = self._combo(AUDIO_DEPTHS, 92)
        depth.setCurrentIndex(1)
        rate = self._combo(AUDIO_RATES, 114)
        rate.setCurrentIndex(1)
        bitrate = MiuixSpinBox()
        bitrate.setRange(64, 15000)
        bitrate.setSingleStep(16)
        bitrate.setValue(320)
        bitrate.setSuffix(" kbps")
        bitrate.setFixedWidth(104)
        prow.addWidget(self._field("编码"))
        prow.addWidget(codec)
        prow.addWidget(self._field("位深"))
        prow.addWidget(depth)
        prow.addWidget(self._field("采样率"))
        prow.addWidget(rate)
        prow.addWidget(self._field("比特率"))
        prow.addWidget(bitrate)
        prow.addStretch(1)
        params.setVisible(False)
        col.addWidget(params)

        imp_box = QWidget()
        imp_row = QHBoxLayout(imp_box)
        imp_row.setContentsMargins(24, 0, 0, 0)
        imp_row.setSpacing(6)
        imp_btn = button("选择文件…", "Ghost", icon="folder")
        imp_label = QLabel("未选择")
        imp_label.setStyleSheet(f"color:{C['faint']}; font-size:10.5px;")
        imp_label.setWordWrap(True)
        imp_row.addWidget(imp_btn)
        imp_row.addWidget(imp_label, 1)
        imp_box.setVisible(False)
        col.addWidget(imp_box)

        self.tracks[kind] = {"enabled": enabled, "keep": keep, "format": fmt,
                             "info": info, "params": params, "codec": codec,
                             "depth": depth, "rate": rate, "bitrate": bitrate,
                             "import_box": imp_box, "import_btn": imp_btn,
                             "import_label": imp_label, "import_path": ""}
        imp_btn.clicked.connect(lambda _c=False, k=kind: self._pick_import(k))
        enabled.toggled.connect(lambda _on, k=kind: self._on_track_toggle(k))
        keep.toggled.connect(lambda _on, k=kind: self._on_track_toggle(k))
        fmt.currentIndexChanged.connect(lambda _i, k=kind: self._on_track_toggle(k))
        codec.currentIndexChanged.connect(lambda _i, k=kind: self._on_track_toggle(k))
        depth.currentIndexChanged.connect(lambda _i, k=kind: self._on_track_toggle(k))
        rate.currentIndexChanged.connect(lambda _i, k=kind: self._on_track_toggle(k))
        bitrate.valueChanged.connect(lambda _v, k=kind: self._on_track_toggle(k))
        return box

    # ------------------------------------------------------------ 右列上方：预览
    def _build_preview_card(self) -> Card:
        card = Card("输出预览")
        card.head.insertWidget(0, IconLabel("export", 17, C["accent"]))
        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setFrameShape(QFrame.NoFrame)
        self.preview_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.preview_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        host = QWidget()
        host.setStyleSheet("background: transparent;")
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 2, 0)
        host_lay.setSpacing(0)
        self.preview_box = QVBoxLayout()
        self.preview_box.setContentsMargins(0, 2, 0, 0)
        self.preview_box.setSpacing(10)
        host_lay.addLayout(self.preview_box)
        host_lay.addStretch(1)
        self.preview_scroll.setWidget(host)
        card.v.addWidget(self.preview_scroll, 1)
        return card

    def _build_log_card(self) -> Card:
        card = Card("输出日志")
        card.head.insertWidget(0, IconLabel("file", 17, C["accent"]))
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.log_view.setStyleSheet(
            "QPlainTextEdit { background:#F7F8FA; border:none; border-radius:10px;"
            " padding:8px 10px; color:#5F6673; font-size:10.5px;"
            " font-family:'Microsoft YaHei UI','Consolas'; }")
        card.v.addWidget(self.log_view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_resep = button("重新分离", "Ghost", icon="refresh")
        row.addWidget(self.btn_resep)
        card.v.addLayout(row)
        self.btn_resep.clicked.connect(lambda: self._start_separation(manual=True))
        return card

    # ------------------------------------------------------------------ 状态
    @staticmethod
    def _set_combo_data(combo: MiuixComboBox, value) -> None:
        for idx in range(combo.count()):
            if combo.itemData(idx) == value:
                combo.setCurrentIndex(idx)
                return

    def _rebuild_tag_chips(self) -> None:
        while self.tag_chips_layout.count():
            item = self.tag_chips_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.tag_chips.clear()
        for tag in self._available_tags:
            chip = TagChip(tag)
            chip.clicked.connect(self._toggle_tag)
            self.tag_chips[tag] = chip
            self.tag_chips_layout.addWidget(chip)

    def _apply_render_defaults(self) -> None:
        defs = settings.load_render_defaults()
        keep_audio = bool(defs.get("keep_audio", True))
        keep_boxes = [tr["keep"] for tr in self.tracks.values()]
        widgets = [self.cmb_encoder, self.cmb_codec, self.cmb_depth,
                   self.cmb_preset, self.radio_vbr, self.radio_cbr,
                   self.spin_bitrate, self.spin_vbr_quality, self.chk_cover,
                   *keep_boxes]
        for w in widgets:
            w.blockSignals(True)
        self._set_combo_data(self.cmb_encoder, defs.get("encoder", "nvenc"))
        self._set_combo_data(self.cmb_codec, defs.get("codec", "av1"))
        self._set_combo_data(self.cmb_depth, int(defs.get("depth", 8)))
        self._set_combo_data(self.cmb_preset, defs.get("preset", "quality"))
        if defs.get("rate_mode") == "cbr":
            self.radio_cbr.setChecked(True)
            self.spin_cbr_bitrate.setValue(int(defs.get("bitrate", 5500)))
        else:
            self.radio_vbr.setChecked(True)
            self.spin_bitrate.setValue(int(defs.get("bitrate", 5500)))
        self.spin_vbr_quality.setValue(int(defs.get("vbr_quality", 0)))
        self.chk_cover.setChecked(bool(defs.get("export_cover", True)))
        for box in keep_boxes:
            box.setChecked(keep_audio)
        for w in widgets:
            w.blockSignals(False)
        self._on_rate_mode(self.radio_vbr.isChecked())
        self._on_video_option()
        self._update_audio_controls()

    def on_settings_updated(self) -> None:
        self._available_tags = settings.load_export_tags()
        self._rebuild_tag_chips()
        if not self._running:
            self._apply_render_defaults()
        self._sync_tags_from_name()
        self.refresh_toolchain()
        self._refresh_preview()
        self._refresh_run_state()

    def refresh_toolchain(self) -> None:
        self.tool = render.toolchain_info()
        nvenc_ok = bool(self.tool.get("nvenc_ok"))
        amf_ok = bool(self.tool.get("amf_ok"))
        cpu_ok = bool(self.tool.get("cpu_ok"))
        if not nvenc_ok and self.cmb_encoder.currentData() == "nvenc":
            fallback = "amf" if amf_ok else ("cpu" if cpu_ok else "")
            if fallback:
                self.cmb_encoder.blockSignals(True)
                self._set_combo_data(self.cmb_encoder, fallback)
                self.cmb_encoder.blockSignals(False)
        cur_enc = str(self.cmb_encoder.currentData() or "nvenc").lower()
        pref = settings.load_render_defaults().get("codec", "av1")
        best = render.preferred_codec_for_encoder(cur_enc, pref, info=self.tool)
        self.cmb_codec.blockSignals(True)
        self._set_combo_data(self.cmb_codec, best)
        self.cmb_codec.blockSignals(False)
        self._sync_encoder_codecs()
        self._on_video_option()
        ver = self.tool.get("version") or ""
        amf_encs = " / ".join(
            render.CODEC_NAMES[k] for k in (self.tool.get("amf_encoders") or {})
        ) or "未检测到"
        cpu_encs = ", ".join((self.tool.get("cpu_encoders") or {}).values()) or "x264/x265"
        gpu_dev = settings.load_gpu_device()
        vendor, idx = settings.parse_gpu_device(gpu_dev)
        if vendor == "cpu":
            gpu_txt = "仅 CPU"
        elif vendor in ("nvidia", "amd", "intel") and idx.isdigit():
            gpu_txt = f"{vendor.upper()} #{idx}"
        else:
            gpu_txt = "自动 GPU"
        self.cmb_encoder.setToolTip(
            f"NVENC：{ver or self.tool.get('reason') or '不可用'}，设备：{gpu_txt}\n"
            f"AMD AMF：{amf_encs}\n"
            f"CPU 软编：{cpu_encs}"
        )
        self._refresh_run_state()

    def _append_log(self, text: str) -> None:
        if not text:
            return
        line = time.strftime("%H:%M:%S") + "  " + text.strip()
        self.log_view.appendPlainText(line)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _clear_log(self) -> None:
        self.log_view.clear()

    def set_project(self, project: dict | None) -> None:
        changed = project is not self.project
        if changed and self.sep_job is not None:
            job = self.sep_job
            self.sep_job = None
            for sig in ("progressed", "done", "failed", "finished"):
                s = getattr(job, sig, None)
                if s is not None:
                    try:
                        s.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            job.cancel()
            job.wait(3000)
        if changed:
            for tr in self.tracks.values():
                tr["import_path"] = ""
                tr["import_label"].setText("未选择")
                tr["import_label"].setToolTip("")
        self.project = project
        if not self._running:
            self._render_phase = "idle"
        self._render_result = None
        if project is not None:
            saved = ((project.get("artifacts") or {}).get("render") or {})
            if saved:
                self._render_result = {"meta": saved}
        if changed:
            self._sep_auto_failed = False
            self._clear_log()
        self._refresh_source()
        self._load_name()
        self._refresh_status()
        if project is not None and changed:
            meta = project.get("meta") or {}
            self._append_log(f"工程：{meta.get('title') or '未命名'} - "
                             f"{meta.get('artist') or ''}")
            self._append_log("视频源：" + (self.line_source.text() or "—"))
            work = projects.workdir(project)
            self._append_log("⑤ main.ass：" +
                             ("已就绪" if (work / "main.ass").is_file() else "缺失"))
            self._append_log("伴奏：" + self._sep_log_text())
        if project is not None and changed:
            state = separate.status(project)
            auto_sep = bool(settings.load().get("auto_separate_on_open", True))
            if state["state"] in ("missing", "stale"):
                if not auto_sep:
                    self._append_log("伴奏：已关闭自动分离，可在 ③ 或下方按钮手动分离")
                elif (not self._sep_auto_failed
                      and self._needs_separation()
                      and state["toolchain"].get("ok")):
                    self._start_separation()
        self.btn_resep.setText(
            "开始分离" if self._sep_state in ("missing", "stale") else "重新分离"
        )
        self._update_audio_controls()
        self._refresh_preview()
        self._refresh_run_state()

    def refresh_meta(self) -> None:
        if not self.tool.get("ok"):
            self.refresh_toolchain()
        if not self.project:
            return
        if self.sep_job is not None and self.sep_job.isRunning():
            self._refresh_run_state()
            return
        self._refresh_status()
        self._update_audio_controls()
        self._refresh_preview()
        self._refresh_run_state()

    def set_status(self, status: str | None) -> None:
        if status == "running" and not self._running:
            self._set_running(True)

    def _sep_log_text(self) -> str:
        if self._sep_state == "ready":
            return f"就绪：{self._sep_size / 1048576:.1f}MB，MelBand RoFormer"
        if self._sep_state == "running":
            return "正在分离…"
        if self._sep_state == "failed":
            return "分离失败：" + (self._sep_reason or "未知错误")
        return "未就绪" + ("：" + self._sep_reason if self._sep_reason else "")

    def _refresh_source(self) -> None:
        if not self.project:
            self.line_source.setText("")
            return
        src = self.project.get("source") or {}
        text = src.get("url") or src.get("path") or ""
        if text and not text.lower().startswith(("http://", "https://")):
            text = Path(text).name or str(text)
        self.line_source.setText(text)
        self.line_source.setToolTip(str(src.get("url") or src.get("path") or ""))

    def _load_name(self) -> None:
        default = ""
        if self.project:
            saved = (self.project.get("render") or {}).get("name")
            meta = self.project.get("meta") or {}
            title = meta.get("title") or "未命名"
            artist = meta.get("artist") or ""
            defaults = settings.load_default_export_tags()
            if not saved:
                self._tags = list(defaults)
            tags = "/".join(self._tags) if self._tags else ""
            default = (f"【{tags}】 " if tags else "") + title
            if artist:
                default += f" - {artist}"
            if saved:
                default = str(saved).replace("[", "【").replace("]", "】")
        self.name_edit.blockSignals(True)
        self.name_edit.setText(default)
        self.name_edit.blockSignals(False)
        self._sync_tags_from_name()

    def _on_name_changed(self, _text: str) -> None:
        self._sync_tags_from_name()
        self._refresh_preview()

    def _sync_tags_from_name(self) -> None:
        text = self.name_edit.text()
        match = re.match(r"^[\[【]([^\]】]*)[\]】]\s*", text)
        current: list[str] = []
        if match:
            raw = match.group(1).replace("／", "/")
            current = [t.strip() for t in raw.split("/") if t.strip()]
        known = [t for t in self._available_tags if t in current]
        others = [t for t in current if t not in self._available_tags]
        self._tags = known + others
        for tag, chip in self.tag_chips.items():
            chip.set_selected(tag in self._tags)

    def _toggle_tag(self, tag: str) -> None:
        if tag in self._tags:
            self._tags = [t for t in self._tags if t != tag]
        else:
            known = [t for t in self._available_tags if t in set(self._tags) | {tag}]
            others = [t for t in self._tags if t not in self._available_tags and t != tag]
            self._tags = known + others
        text = self.name_edit.text()
        body = re.sub(r"^[\[【][^\]】]*[\]】]\s*", "", text) or \
            ((self.project or {}).get("meta", {}).get("title") or "")
        prefix = f"【{'/'.join(self._tags)}】 " if self._tags else ""
        self.name_edit.setText(prefix + body)
        self._sync_tags_from_name()
        self._refresh_preview()

    def _planned(self) -> list[dict]:
        if not self.project:
            return []
        return render.planned_outputs(self.project, self._params())

    def _needs_separation(self) -> bool:
        return any(item["kind"] == "inst" and item["format"] != "import"
                   for item in self._planned())

    def _refresh_status(self) -> None:
        if not self.project:
            self._sep_state = "unavailable"
            self._sep_reason = "没有工程"
            self._sep_size = 0
            return
        state = separate.status(self.project)
        self._sep_state = state["state"]
        self._sep_reason = state.get("reason") or ""
        self._sep_size = state.get("size") or 0

    # ------------------------------------------------------------------ 预览
    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                RenderPage._clear_layout(item.layout())

    def _status_label(self, text: str, color: str) -> QLabel:
        lab = QLabel(text)
        lab.setStyleSheet(f"font-size:10px; color:{color};")
        return lab

    def _bar(self) -> QProgressBar:
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(3)
        bar.setStyleSheet(_BAR_QSS)
        bar.hide()
        return bar

    def _preview_row(self, item: dict) -> QWidget:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(5)

        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(IconLabel("audio", 15, C["accent"]))
        title = QLabel(item["label"])
        title.setStyleSheet("font-size:12.5px; font-weight:600; color:#1E2430;")
        head.addWidget(title)
        english = QLabel(LANG.get(item["kind"], ""))
        english.setStyleSheet("font-size:10.5px; color:#A2A8B3;")
        head.addWidget(english)
        head.addStretch(1)
        track_status = self._status_label(*self._track_status(item))
        head.addWidget(track_status)
        col.addLayout(head)

        video_name = QLabel(item["filename"])
        video_name.setWordWrap(True)
        video_name.setStyleSheet("font-size:11.5px; font-weight:500; color:#2A2F3A;")
        col.addWidget(video_name)

        video_status = self._status_label(*self._file_status(item, item["path"], "video"))
        vrow = QHBoxLayout()
        vrow.setSpacing(8)
        vkey = QLabel("Video")
        vkey.setStyleSheet("font-size:10.5px; color:#A2A8B3;")
        vval = QLabel(item["video_line"])
        vval.setWordWrap(True)
        vval.setStyleSheet("font-size:11px; color:#5F6673;")
        vrow.addWidget(vkey, 0, Qt.AlignTop)
        vrow.addWidget(vval, 1)
        vrow.addWidget(video_status, 0, Qt.AlignTop)
        col.addLayout(vrow)
        vbar = self._bar()
        col.addWidget(vbar)

        mux_status = self._status_label(*self._file_status(item, item["path"], "mux"))
        mrow = QHBoxLayout()
        mrow.setSpacing(8)
        mkey = QLabel("Audio")
        mkey.setStyleSheet("font-size:10.5px; color:#A2A8B3;")
        mval = QLabel(item["audio_line"] + f" - {item.get('mux_audio_size_mb', 0):.0f}MB")
        mval.setWordWrap(True)
        mval.setStyleSheet("font-size:11px; color:#5F6673;")
        mrow.addWidget(mkey, 0, Qt.AlignTop)
        mrow.addWidget(mval, 1)
        mrow.addWidget(mux_status, 0, Qt.AlignTop)
        col.addLayout(mrow)
        mbar = self._bar()
        col.addWidget(mbar)

        side_name = None
        side_status = None
        sbar = None
        if item.get("keep"):
            side_status = self._status_label(*self._file_status(item, item.get("audio_path"), "side"))
            name_row = QHBoxLayout()
            name_row.setSpacing(8)
            side_name = QLabel("  " + (item.get("audio_filename") or ""))
            side_name.setWordWrap(True)
            side_name.setStyleSheet("font-size:11px; color:#4A5160;")
            name_row.addWidget(side_name, 1)
            name_row.addWidget(side_status, 0, Qt.AlignTop)
            col.addLayout(name_row)
            srow = QHBoxLayout()
            srow.setSpacing(8)
            skey = QLabel("Audio")
            skey.setStyleSheet("font-size:10.5px; color:#A2A8B3;")
            sval = QLabel(item["audio_line"] + f" - {item.get('audio_size_mb', 0):.0f}MB")
            sval.setWordWrap(True)
            sval.setStyleSheet("font-size:11px; color:#5F6673;")
            srow.addWidget(skey, 0, Qt.AlignTop)
            srow.addWidget(sval, 1)
            col.addLayout(srow)
            sbar = self._bar()
            col.addWidget(sbar)

        self._preview_rows.append({
            "item": item,
            "track_status": track_status,
            "video_status": video_status, "video_bar": vbar,
            "mux_status": mux_status, "mux_bar": mbar,
            "side_status": side_status, "side_bar": sbar,
        })
        return box

    def _import_missing(self, item: dict) -> bool:
        return (item["format"] == "import"
                and not Path(item.get("import") or "").is_file())

    def _track_status(self, item: dict) -> tuple[str, str]:
        if self._import_missing(item):
            return "待选择文件", C["warn"]
        if item["kind"] == "inst" and item["format"] != "import" and self._sep_state != "ready":
            return "伴奏未就绪", C["warn"]
        if self._render_phase == "encoding":
            return "视频轨压制中", C["accent"]
        if self._render_phase == "muxing":
            return "封装中", C["accent"]
        if self._render_phase == "done":
            path = item.get("path")
            if path and Path(path).is_file():
                return "已完成", C["ok"]
            return "待合成", "#8A909C"
        if self._render_phase == "failed":
            return "失败", C["bad"]
        path = item.get("path")
        if path and Path(path).is_file():
            return "已完成", C["ok"]
        return "待合成", "#8A909C"

    def _file_status(self, item: dict, path: str | None,
                     role: str = "video") -> tuple[str, str]:
        if self._import_missing(item):
            return "待选择文件", C["warn"]
        if item["kind"] == "inst" and self._sep_state != "ready" and item["format"] != "import":
            return "伴奏未就绪", C["warn"]
        if self._render_phase == "encoding":
            return ("编码中", C["accent"]) if role == "video" else (
                "等待封装", "#8A909C") if role == "mux" else (
                "等待提取", "#8A909C")
        if self._render_phase == "muxing":
            return ("已完成", C["ok"]) if role == "video" else (
                "封装中", C["accent"]) if role == "mux" else (
                "提取音轨中", C["accent"])
        if path and Path(path).is_file():
            return "已完成", C["ok"]
        return "待输出", "#8A909C"

    def _preview_separator(self) -> QWidget:
        line = QWidget()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background:{C['line']};")
        return line

    def _preview_hint(self, text: str, color: str = "#8A909C") -> None:
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet(f"font-size:11.5px; color:{color};")
        self.preview_box.addWidget(lab)

    def _refresh_preview(self) -> None:
        self._clear_layout(self.preview_box)
        self._preview_rows = []
        if not self.project:
            self._preview_hint("打开工程后显示")
            return
        prev = render.preview(self.project, self._params())
        if not prev:
            self._preview_hint("读取视频信息失败", C["warn"])
            return
        items = prev.get("items") or []
        if not items:
            self._preview_hint("没有勾选任何音频轨，不会输出文件。", C["warn"])
            return
        for i, item in enumerate(items):
            if i:
                self.preview_box.addWidget(self._preview_separator())
            self.preview_box.addWidget(self._preview_row(item))

        if self.chk_cover.isChecked():
            self.preview_box.addWidget(self._preview_separator())
            cover_box = QWidget()
            ccol = QVBoxLayout(cover_box)
            ccol.setContentsMargins(0, 0, 0, 0)
            ccol.setSpacing(5)
            chead = QHBoxLayout()
            chead.setSpacing(6)
            chead.addWidget(IconLabel("image", 15, C["accent"]))
            ctitle = QLabel("封面")
            ctitle.setStyleSheet("font-size:12.5px; font-weight:600; color:#1E2430;")
            chead.addWidget(ctitle)
            chead.addStretch(1)
            ccol.addLayout(chead)
            cover_name = prev.get("cover_filename") or "封面.jpg"
            cover_path = Path(items[0]["path"]).parent / cover_name
            cname = QLabel(cover_name)
            cname.setWordWrap(True)
            cname.setStyleSheet("font-size:11px; color:#4A5160;")
            ccol.addWidget(cname)
            cstat = self._status_label(
                *("已存在", C["ok"]) if cover_path.is_file()
                else ("将导出", "#8A909C"))
            crow = QHBoxLayout()
            crow.addStretch(1)
            crow.addWidget(cstat)
            ccol.addLayout(crow)
            self.preview_box.addWidget(cover_box)

        total = QLabel(f"预计合计约 {prev.get('total_mb', 0):.0f}MB")
        total.setStyleSheet("font-size:10.5px; color:#A2A8B3;")
        total.setAlignment(Qt.AlignRight)
        self.preview_box.addWidget(total)

    def _set_preview_status(self, kind: str, text: str, color: str,
                            bar_value: int | None = None) -> None:
        for row in self._preview_rows:
            lab = row.get(f"{kind}_status")
            if lab is None:
                continue
            lab.setText(text)
            lab.setStyleSheet(f"font-size:10px; color:{color};")
            bar = row.get(f"{kind}_bar")
            if bar is None:
                continue
            if bar_value is None:
                bar.hide()
            else:
                bar.setValue(max(0, min(100, bar_value)))
                bar.show()

    # ------------------------------------------------------------------ 联动
    def _refresh_source_labels(self) -> None:
        for kind, tr in self.tracks.items():
            fmt = tr["format"].currentData()
            if not self.project:
                line = "—"
            elif fmt == "import":
                line = ("导入文件：" + Path(tr["import_path"]).name
                        if tr.get("import_path") else "导入文件：未选择")
            elif kind == "inst" and self._sep_state != "ready":
                line = "未就绪"
            else:
                line = render.source_audio_line(self.project, kind, self._params())
            if fmt == "import":
                tr["info"].setText(line)
            else:
                prefix = TRACKS[kind][2]
                tr["info"].setText(f"{prefix}：{line}")

    def _update_audio_controls(self) -> None:
        for kind, tr in self.tracks.items():
            enabled = tr["enabled"].isChecked()
            keep = tr["keep"].isChecked()
            tr["keep"].setEnabled(enabled)
            tr["format"].setEnabled(enabled)
            fmt = tr["format"].currentData()
            custom = enabled and fmt == "wav"
            importing = enabled and fmt == "import"
            tr["params"].setVisible(custom)
            tr["import_box"].setVisible(importing)
            tr["import_btn"].setEnabled(enabled)
            codec = tr["codec"].currentData() if custom else "wav"
            tr["codec"].setEnabled(custom)
            tr["rate"].setEnabled(custom and codec != "opus")
            lossless = codec in ("wav", "flac", "alac")
            lossy = codec in ("aac", "opus", "mp3")
            tr["depth"].setEnabled(custom and lossless)
            tr["bitrate"].setEnabled(custom and lossy)
            if custom and codec in ("flac", "alac") and int(tr["depth"].currentData() or 24) >= 32:
                tr["depth"].blockSignals(True)
                self._set_combo_data(tr["depth"], 24)
                tr["depth"].blockSignals(False)
            if custom and codec == "opus" and int(tr["rate"].currentData() or 48000) != 48000:
                tr["rate"].blockSignals(True)
                self._set_combo_data(tr["rate"], 48000)
                tr["rate"].blockSignals(False)
            if custom and codec == "mp3" and int(tr["rate"].currentData() or 48000) > 48000:
                tr["rate"].blockSignals(True)
                self._set_combo_data(tr["rate"], 48000)
                tr["rate"].blockSignals(False)
            if custom and lossless:
                depth = int(tr["depth"].currentData() or 24)
                rate = int(tr["rate"].currentData() or 48000)
                factor = 0.55 if codec in ("flac", "alac") else 1.0
                tr["bitrate"].setValue(int(rate * depth * 2 * factor // 1000))
            elif custom and lossy:
                max_br = 320 if codec == "mp3" else 512
                if tr["bitrate"].value() > max_br:
                    tr["bitrate"].setValue(max_br)
                elif tr["bitrate"].value() < 64:
                    tr["bitrate"].setValue(192)
        self._refresh_source_labels()

    def _pick_import(self, kind: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择音频文件", "",
            "音频文件 (*.wav *.flac *.aac *.m4a *.mp3 *.opus *.ogg);;所有文件 (*.*)")
        if not path:
            return
        tr = self.tracks[kind]
        tr["import_path"] = path
        tr["import_label"].setText(Path(path).name)
        tr["import_label"].setToolTip(path)
        self._on_track_toggle(kind)

    def _on_track_toggle(self, _kind: str = "") -> None:
        self._update_audio_controls()
        self._refresh_preview()
        self._refresh_run_state()

    def _on_rate_mode(self, _checked: bool = True) -> None:
        vbr = self.radio_vbr.isChecked()
        for w in (self.spin_bitrate, self.spin_vbr_quality):
            w.setEnabled(vbr)
        self.spin_cbr_bitrate.setEnabled(not vbr)
        self._refresh_preview()

    def _sync_encoder_codecs(self) -> None:
        tinfo = getattr(self, "tool", None)
        if not tinfo:
            return
        enc = str(self.cmb_encoder.currentData() or "nvenc").lower()
        sup = render.supported_codecs_for_encoder(enc, info=tinfo)
        model = self.cmb_codec.model()
        if isinstance(model, QStandardItemModel):
            for idx in range(self.cmb_codec.count()):
                c = str(self.cmb_codec.itemData(idx) or "").lower()
                item = model.item(idx)
                if item is not None:
                    item.setEnabled(bool(sup.get(c, True)))
        cur = str(self.cmb_codec.currentData() or "av1").lower()
        if not sup.get(cur, False):
            best = render.preferred_codec_for_encoder(enc, cur, info=getattr(self, "tool", None) or None)
            self.cmb_codec.blockSignals(True)
            self._set_combo_data(self.cmb_codec, best)
            self.cmb_codec.blockSignals(False)

    def _on_video_option(self, _index: int = 0) -> None:
        self._sync_encoder_codecs()
        codec = self.cmb_codec.currentData()
        enc = self.cmb_encoder.currentData()
        self.cmb_depth.setEnabled(codec in ("hevc", "av1"))
        if codec == "h264" and self.cmb_depth.currentData() == 10:
            self.cmb_depth.setCurrentIndex(0)
        if enc == "cpu":
            self.lbl_vbr_quality.setText("CRF 质量")
            self.spin_vbr_quality.setToolTip(
                "0 = 按目标码率；1~51 = CRF 恒定质量，值越小画质越高，推荐 18~24"
            )
        elif enc == "amf":
            self.lbl_vbr_quality.setText("QVBR 质量")
            self.spin_vbr_quality.setToolTip(
                "0 = VBR 峰值模式；1~51 = AMD AMF QVBR 质量目标，值越小画质越高，推荐 18~26"
            )
        else:
            self.lbl_vbr_quality.setText("VBR 质量")
            self.spin_vbr_quality.setToolTip(
                "0 = 自动；1~51 = NVENC 目标质量，值越小画质越高"
            )
        self._refresh_preview()
        self._refresh_run_state()

    # ------------------------------------------------------------------ 分离
    def _start_separation(self, manual: bool = False) -> None:
        if not self.project or (self.sep_job is not None and self.sep_job.isRunning()):
            return
        tool = separate.toolchain_info()
        if not tool.get("ok"):
            self.notified.emit(tool.get("reason") or "分离引擎不可用")
            return
        self._sep_state = "running"
        self._sep_reason = ""
        self._sep_size = 0
        self._sep_logged = set()
        self._refresh_run_state()
        self.status_hint.setText("正在分离伴奏…")
        self._append_log("开始分离伴奏：MelBand RoFormer，MiliKara 内置")
        job = SeparationJob(self.project, self)
        self.sep_job = job
        job.progressed.connect(lambda pct, msg, j=job: self._on_sep_progress(pct, msg, j))
        job.done.connect(lambda meta, j=job: self._on_sep_done(meta, j))
        job.failed.connect(lambda err, j=job: self._on_sep_failed(err, j))
        job.finished.connect(job.deleteLater)
        job.start()
        if manual:
            self.notified.emit("开始分离伴奏")

    def _on_sep_progress(self, pct: int, msg: str, job=None) -> None:
        if job is not None and job is not self.sep_job:
            return
        self.status_hint.setText(f"伴奏分离中 {pct}%")
        self.sepProgress.emit(pct, msg)
        for mark in (10, 50, 90):
            if pct >= mark and mark not in self._sep_logged:
                self._sep_logged.add(mark)
                self._append_log(f"伴奏分离进度：{mark}%")

    def _on_sep_done(self, meta: dict, job=None) -> None:
        if job is not None and job is not self.sep_job:
            return
        self.sep_job = None
        self._sep_state = "ready"
        self._sep_size = int(meta.get("instrumental_size") or 0)
        self._append_log(
            f"伴奏分离完成：{self._sep_size / 1048576:.1f}MB / "
            f"{meta.get('elapsed_s', 0):.1f}s")
        self._refresh_source_labels()
        self.refresh_meta()
        self.sepDone.emit(meta)
        self.notified.emit("伴奏已就绪")

    def _on_sep_failed(self, err: str, job=None) -> None:
        if job is not None and job is not self.sep_job:
            return
        self.sep_job = None
        self._sep_state = "failed"
        self._sep_reason = err
        self._sep_auto_failed = True
        self._append_log("伴奏分离失败：" + err)
        self.refresh_meta()
        self.sepFailed.emit(err)
        if err != "已取消":
            self.notified.emit("伴奏分离失败：" + err)

    # ------------------------------------------------------------------ 运行
    def _params(self) -> dict:
        render_defs = settings.load_render_defaults()
        p = {
            "encoder": self.cmb_encoder.currentData() or "nvenc",
            "codec": self.cmb_codec.currentData(),
            "rate_mode": "vbr" if self.radio_vbr.isChecked() else "cbr",
            "bitrate": (self.spin_bitrate.value() if self.radio_vbr.isChecked()
                        else self.spin_cbr_bitrate.value()),
            "vbr_quality": self.spin_vbr_quality.value(),
            "preset": self.cmb_preset.currentData(),
            "depth": self.cmb_depth.currentData(),
            "decode": render_defs.get("decode", "hw"),
            "gpu_device": settings.load_gpu_device(),
            "export_cover": self.chk_cover.isChecked(),
            "name": self.name_edit.text().strip(),
        }
        for kind, tr in self.tracks.items():
            p[f"{kind}_enabled"] = tr["enabled"].isChecked()
            p[f"{kind}_keep"] = tr["keep"].isChecked()
            p[f"{kind}_format"] = tr["format"].currentData()
            p[f"{kind}_codec"] = tr["codec"].currentData()
            p[f"{kind}_depth"] = tr["depth"].currentData()
            p[f"{kind}_rate"] = tr["rate"].currentData()
            p[f"{kind}_bitrate"] = tr["bitrate"].value()
            p[f"{kind}_import"] = tr.get("import_path") or ""
        return p

    def _refresh_run_state(self) -> None:
        if not self.project:
            self.btn_run.setEnabled(False)
            self.status_hint.setText("打开工程后在这里压制导出")
            return
        outputs = self._planned()
        if not outputs:
            self.btn_run.setEnabled(False)
            self.status_hint.setText("没有勾选任何音频轨：在「处理音频轨」里勾选原唱 on vocal / 伴奏 off vocal")
            return
        for item in outputs:
            if item["format"] == "import":
                imp = item.get("import") or ""
                if not imp or not Path(imp).is_file():
                    self.btn_run.setEnabled(False)
                    self.status_hint.setText(f"请选择「{item['label']}」的导入音频文件")
                    return
        work = projects.workdir(self.project)
        has_ass = (work / "main.ass").is_file()
        need_sep = self._needs_separation()
        sep_ready = (self._sep_state == "ready") or not need_sep
        enc = self.cmb_encoder.currentData() or "nvenc"
        codec = self.cmb_codec.currentData() or "hevc"
        depth = int(self.cmb_depth.currentData() or 8)
        amf_encs = self.tool.get("amf_encoders") or {}
        enc_err = ""
        if enc == "nvenc":
            enc_ok = bool(self.tool.get("nvenc_ok"))
            if not enc_ok:
                if self.tool.get("amf_ok"):
                    enc_err = "NVENC 不可用：请在上方切换为「AMD AMF」或「CPU」"
                elif self.tool.get("cpu_ok"):
                    enc_err = "NVENC 不可用：请在上方将编码器切换为「CPU」"
                else:
                    enc_err = self.tool.get("reason") or "压制工具链不可用"
        elif enc == "amf":
            if not self.tool.get("amf_ok"):
                enc_ok = False
                enc_err = "未检测到可用的 AMD AMF 编码器：请确认 A 卡/核显驱动或切换 NVENC / CPU"
            elif codec not in amf_encs:
                enc_ok = False
                supported = " / ".join(render.CODEC_NAMES[k] for k in amf_encs)
                enc_err = (
                    f"当前 A 卡/核显不支持 {render.CODEC_NAMES.get(codec, codec)} AMF，"
                    f"支持：{supported}"
                )
            elif codec == "hevc" and depth >= 10 and not self.tool.get("amf_10bit_ok"):
                enc_ok = False
                enc_err = "当前 A 卡/核显驱动不支持 10-bit HEVC AMF，请将位深改为 8 bit"
            else:
                enc_ok = True
        else:
            enc_ok = bool(self.tool.get("cpu_ok"))
            if not enc_ok:
                enc_err = self.tool.get("reason") or "缺少 ffmpeg，无法使用 CPU 软编"
        ready = bool(enc_ok and has_ass and sep_ready
                     and not self._running and self.render_job is None)
        self.btn_run.setEnabled(ready)
        if self._running or self.render_job is not None:
            return
        if not enc_ok:
            self.status_hint.setText(enc_err)
            return
        if not has_ass:
            self.status_hint.setText("还没有 main.ass：先完成 ⑤ 应用模板")
        elif self._sep_state == "running" and need_sep:
            self.status_hint.setText("正在分离伴奏，完成后即可开始压制")
        elif not sep_ready:
            self.status_hint.setText("伴奏未就绪：" + (self._sep_reason or "请重新分离"))
        elif self._render_result:
            meta = self._render_result.get("meta") or {}
            self.status_hint.setText(
                f"完成：{meta.get('total_size', 0) / 1048576:.1f}MB · "
                f"{render.elapsed_text(meta.get('elapsed_s', 0))} · "
                f"{len(meta.get('files') or [])} 个视频 / "
                f"{len(meta.get('audio_files') or [])} 个音轨")
        else:
            self.status_hint.setText("就绪：一次编码视频，输出勾选保留的音轨")

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.btn_run.setEnabled(not running)
        self.btn_cancel.setVisible(running)
        widgets = [
            self.cmb_encoder, self.cmb_codec, self.cmb_depth, self.cmb_preset,
            self.radio_vbr, self.radio_cbr,
            self.spin_bitrate, self.spin_cbr_bitrate, self.spin_vbr_quality,
            self.chk_cover, self.name_edit, self.btn_resep, self.btn_folder,
            self.btn_manage_tags,
        ]
        for kind, tr in self.tracks.items():
            widgets += [tr["enabled"], tr["keep"], tr["format"],
                        tr["codec"], tr["depth"], tr["rate"], tr["bitrate"],
                        tr["import_btn"]]
        for w in widgets:
            w.setEnabled(not running)
        if not running:
            self._on_rate_mode(self.radio_vbr.isChecked())
            self._update_audio_controls()
        if running:
            self.progress.setValue(0)
            self.progress.show()
        else:
            self.progress.hide()

    def _run(self) -> None:
        if not self.project or self._running:
            return
        if self.render_job is not None:
            return
        if not self._planned():
            self.notified.emit("先勾选「原唱 on vocal」或「伴奏 off vocal」")
            return
        if self._needs_separation() and self._sep_state != "ready":
            self.notified.emit("等伴奏分离完成后再开始压制")
            return
        p = self._params()
        enc_label = render.ENCODER_NAMES.get(p["encoder"], p["encoder"].upper())
        self._append_log(
            f"开始压制：{enc_label} / {render.CODEC_NAMES.get(p['codec'], p['codec'])} / "
            f"{p['rate_mode'].upper()} {p['bitrate']}kbps / "
            f"{'保留原唱' if p['orig_keep'] else '不保留原唱'}、"
            f"{'保留伴奏' if p['inst_keep'] else '不保留伴奏'}")
        self._set_running(True)
        self._render_phase = "encoding"
        self.status_hint.setText("刚开始压制…")
        self._refresh_run_state()
        job = RenderJob(self.project, projects.workdir(self.project), p, self)
        self.render_job = job
        job.progressed.connect(lambda pct, msg, j=job: self._on_render_progress(pct, msg, j))
        job.logged.connect(lambda line, j=job: self._append_log(line) if j is self.render_job else None)
        job.done.connect(lambda payload, j=job: self._on_render_done(payload, j))
        job.failed.connect(lambda err, j=job: self._on_render_failed(err, j))
        job.finished.connect(job.deleteLater)
        job.start()

    def _cancel(self) -> None:
        if self.render_job is not None and self.render_job.isRunning():
            self.render_job.cancel()
            self.status_hint.setText("取消中…")
            self._append_log("请求取消压制")

    def _on_render_progress(self, pct: int, msg: str, job=None) -> None:
        if job is not None and job is not self.render_job:
            return
        self.progress.show()
        self.progress.setValue(max(0, min(100, pct)))
        self.status_hint.setText(msg)
        if pct < 80:
            self._render_phase = "encoding"
            self._set_preview_status("track", "视频轨压制中", C["accent"], None)
            self._set_preview_status("video", f"编码中 {pct}%", C["accent"], pct)
            self._set_preview_status("mux", "等待封装", "#8A909C", None)
            self._set_preview_status("side", "等待提取", "#8A909C", None)
        elif pct < 98:
            self._render_phase = "muxing"
            self._set_preview_status("track", "封装中", C["accent"], None)
            self._set_preview_status("video", "已完成", C["ok"], None)
            self._set_preview_status("mux", "封装中", C["accent"], None)
            if pct >= 85:
                self._set_preview_status("side", f"提取音轨中 {pct}%",
                                         C["accent"], pct)
            else:
                self._set_preview_status("side", "等待提取", "#8A909C", None)
        else:
            self._render_phase = "muxing"
            self._set_preview_status("track", "封装中", C["accent"], None)
            self._set_preview_status("video", "已完成", C["ok"], None)
            self._set_preview_status("mux", "已完成", C["ok"], None)
            self._set_preview_status("side", "已完成", C["ok"], None)

    def _on_render_done(self, payload: dict, job=None) -> None:
        if job is not None and job is not self.render_job:
            return
        self.render_job = None
        self._set_running(False)
        self._render_result = payload
        self._render_phase = "done"
        self._refresh_preview()
        self._set_preview_status("track", "已完成", C["ok"], None)
        self._set_preview_status("video", "已完成", C["ok"], None)
        self._set_preview_status("mux", "已完成", C["ok"], None)
        self._set_preview_status("side", "已完成", C["ok"], None)
        self._refresh_run_state()
        self.finished.emit(payload)
        self.notified.emit("压制完成")

    def _on_render_failed(self, err: str, job=None) -> None:
        if job is not None and job is not self.render_job:
            return
        self.render_job = None
        self._set_running(False)
        self._render_phase = "idle" if err == "已取消" else "failed"
        color = "#8A909C" if err == "已取消" else C["bad"]
        text = "已取消" if err == "已取消" else "失败"
        for kind in ("track", "video", "mux", "side"):
            self._set_preview_status(kind, text, color, None)
        if err == "已取消":
            self.status_hint.setText("已取消")
            self._append_log("压制已取消")
        else:
            self.status_hint.setText("压制失败：" + err)
            self._append_log("压制失败：" + err)
            self.notified.emit("压制失败：" + err)
        self._refresh_run_state()

    # ------------------------------------------------------------------ 其它
    def _open_folder(self) -> None:
        if not self.project:
            return
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(projects.project_dir(self.project))))

    def stop_render(self) -> None:
        job = self.render_job
        self.render_job = None
        if job is not None:
            for sig in ("progressed", "logged", "done", "failed", "finished"):
                s = getattr(job, sig, None)
                if s is not None:
                    try:
                        s.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            job.cancel()
            job.wait(8000)
        self._set_running(False)

    def shutdown(self) -> None:
        jobs = (self.sep_job, self.render_job)
        self.sep_job = None
        self.render_job = None
        for job in jobs:
            if job is not None:
                for sig in ("progressed", "logged", "done", "failed", "finished"):
                    s = getattr(job, sig, None)
                    if s is not None:
                        try:
                            s.disconnect()
                        except (RuntimeError, TypeError):
                            pass
                job.cancel()
                job.wait(5000)
