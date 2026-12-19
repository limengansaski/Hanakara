"""模板参数可视化编辑器 + 实时预览（1080p 基准）。

所有编辑值均按 1080p 填写；预览用真实 aegisub-cli → main.ass → ffmpeg/libass
管线渲染 1920×1080 PlayRes 的合成歌词。父窗口保存时写入 settings.json 的
template_defaults.template_style（用户数据目录），不修改打包资源。
"""
from __future__ import annotations

import copy
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QDialog, QDoubleSpinBox, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSpinBox,
    QTabWidget, QVBoxLayout, QWidget,
)

from core import colors, template_params, template_preview
from . import dialogs


class _PreviewWorker(QThread):
    rendered = Signal(int, str, str)  # seq, path, error

    def __init__(self, seq: int, style: dict, show_translation: bool,
                 multi_singer: bool, workdir: Path, parent=None):
        super().__init__(parent)
        self.seq = seq
        self.style = copy.deepcopy(style)
        self.show_translation = show_translation
        self.multi_singer = multi_singer
        self.workdir = workdir

    def run(self):  # noqa: D401
        try:
            path = template_preview.render_preview(
                self.workdir, self.style,
                show_translation=self.show_translation,
                multi_singer=self.multi_singer)
            self.rendered.emit(self.seq, str(path), "")
        except Exception as exc:  # noqa: BLE001
            self.rendered.emit(self.seq, "", str(exc))


class TemplateStyleDialog(QDialog):
    """按 FIELD_GROUPS 自动生成的分组参数编辑器，右侧防抖实时预览。"""

    def __init__(self, initial: dict | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("模板参数 · 1080p 基准 · 实时预览")
        self.resize(1340, 820)
        self.setMinimumSize(1080, 680)

        self._editors: dict[str, QWidget] = {}
        self._swatches: dict[str, QPushButton] = {}
        self._result_params: dict | None = None
        self._preview_root = Path(tempfile.mkdtemp(prefix="hanakara_tplstyle_"))
        self._preview_worker: _PreviewWorker | None = None
        self._pending_preview: tuple | None = None
        self._preview_seq = 0
        self._closed = False

        self._params = template_params.normalize_params(initial)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(500)
        self._preview_timer.timeout.connect(self._request_preview)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        head = QLabel("模板参数（1080p 基准）")
        head.setStyleSheet("font-size:20px; font-weight:700; color:#1E2430;")
        root.addWidget(head)
        intro = QLabel(
            "这里展示/保存的像素值全部是 1080p 基准。应用模板时按 "
            "PlayResY / 1080 自动缩放；clip pad 按 bord + blur 自动补足，"
            "静态颜色与脚本动态歌手色分开设置。")
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#5F6673; font-size:12px;")
        root.addWidget(intro)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.tabs = QTabWidget()
        self.tabs.setFixedWidth(555)
        for group in template_params.FIELD_GROUPS:
            self.tabs.addTab(self._build_page(group), str(group["page"]))
        body.addWidget(self.tabs)
        body.addLayout(self._build_preview_pane(), 1)
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        self.btn_defaults = QPushButton("恢复默认参数")
        self.btn_defaults.setToolTip("恢复当前 1080p 模板的全部默认值（保存后生效）")
        self.btn_defaults.clicked.connect(self._reset_defaults)
        bottom.addWidget(self.btn_defaults)
        hint = QLabel("保存后回 ⑤ 重新「应用模板」生效；预览只读合成歌词，不会改动工程。")
        hint.setStyleSheet("color:#7E8594; font-size:12px;")
        bottom.addWidget(hint)
        bottom.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        self.btn_save = QPushButton("保存参数")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self.accept)
        bottom.addWidget(self.btn_save)
        root.addLayout(bottom)

        QTimer.singleShot(150, self._request_preview)

    # ------------------------------------------------------------ 控件构造
    def _build_page(self, group: dict) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(7)
        title = QLabel(str(group.get("title") or group.get("page") or ""))
        title.setWordWrap(True)
        title.setStyleSheet("font-weight:700; color:#1E2430; font-size:14px;")
        lay.addWidget(title)
        hint = group.get("hint") or ""
        if hint:
            hint_label = QLabel(hint)
            hint_label.setWordWrap(True)
            hint_label.setStyleSheet("color:#7E8594; font-size:12px;")
            lay.addWidget(hint_label)
        for spec in group.get("fields") or []:
            row = QHBoxLayout()
            row.setSpacing(8)
            label = QLabel(str(spec["label"]))
            label.setWordWrap(True)
            label.setMinimumWidth(252)
            label.setMaximumWidth(270)
            label.setToolTip(str(spec.get("hint") or ""))
            row.addWidget(label)
            row.addWidget(self._make_editor(spec), 1)
            lay.addLayout(row)
        lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _make_editor(self, spec: dict) -> QWidget:
        key, kind = spec["key"], spec["kind"]
        value = self._params[key]
        if kind == "color":
            box = QWidget()
            h = QHBoxLayout(box)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(5)
            edit = QLineEdit(str(value))
            edit.setMinimumWidth(130)
            edit.setPlaceholderText("#RRGGBB 或 &HBBGGRR&")
            edit.setToolTip(str(spec.get("hint") or "可输入 #RRGGBB 或 ASS 颜色 &HBBGGRR&"))
            self._editors[key] = edit
            swatch = QPushButton("")
            swatch.setFixedSize(30, 26)
            swatch.setToolTip("点击选色")
            swatch.clicked.connect(lambda _c=False, k=key: self._pick_color(k))
            self._swatches[key] = swatch
            edit.textChanged.connect(lambda _t, k=key: self._color_text_changed(k))
            edit.textEdited.connect(lambda _t: self._schedule_preview())
            h.addWidget(edit, 1)
            h.addWidget(swatch)
            self._color_text_changed(key, trigger=False)
            return box
        if kind == "bool":
            w = QCheckBox("启用")
            w.setChecked(bool(value))
            w.toggled.connect(lambda _v: self._schedule_preview())
            self._editors[key] = w
            return w
        if kind == "int":
            w = QSpinBox()
            w.setRange(int(spec["lo"]), int(spec["hi"]))
            w.setSingleStep(max(1, int(spec.get("step") or 1)))
            if key.endswith("_ms"):
                w.setSuffix(" ms")
            w.setValue(int(round(float(value))))
            w.valueChanged.connect(lambda _v: self._schedule_preview())
            self._editors[key] = w
            return w
        # px / ratio
        w = QDoubleSpinBox()
        w.setDecimals(2)
        w.setRange(float(spec["lo"]), float(spec["hi"]))
        w.setSingleStep(float(spec.get("step") or 0.5))
        if kind == "px":
            w.setSuffix(" px")
        else:
            w.setSingleStep(float(spec.get("step") or 0.05))
        w.setValue(float(value))
        w.valueChanged.connect(lambda _v: self._schedule_preview())
        self._editors[key] = w
        return w

    def _build_preview_pane(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(7)
        top = QHBoxLayout()
        title = QLabel("实时预览 · 1920×1080 PlayRes（显示缩至 640×360）")
        title.setStyleSheet("font-weight:700; color:#1E2430;")
        top.addWidget(title)
        top.addStretch(1)
        self.chk_translation = QCheckBox("显示翻译行")
        self.chk_translation.setChecked(True)
        self.chk_translation.toggled.connect(lambda _v: self._schedule_preview())
        top.addWidget(self.chk_translation)
        self.chk_multi_singer = QCheckBox("多歌手渐变色（否则单歌手纯色）")
        self.chk_multi_singer.setChecked(True)
        self.chk_multi_singer.toggled.connect(lambda _v: self._schedule_preview())
        top.addWidget(self.chk_multi_singer)
        col.addLayout(top)

        self.preview_label = QLabel("正在准备 1080p 实时预览…")
        self.preview_label.setFixedSize(640, 360)
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setWordWrap(True)
        self.preview_label.setStyleSheet(
            "background:#202020; color:#C7CBD3; border-radius:8px; font-size:12px;")
        col.addWidget(self.preview_label, 0, Qt.AlignHCenter)
        self.preview_status = QLabel(
            "第一行：已唱 overlay + 发光 shadow + 注音；第二行：未唱 base + 注音。"
            "另含 1c 填充 / 2c 次填充 / 3c 描边 / 4c 投影。")
        self.preview_status.setWordWrap(True)
        self.preview_status.setStyleSheet("color:#7E8594; font-size:12px;")
        col.addWidget(self.preview_status)
        col.addStretch(1)
        return col

    # ------------------------------------------------------------ 取/写值
    def _collect(self) -> dict:
        raw: dict = {}
        for key, widget in self._editors.items():
            spec = template_params.FIELD_BY_KEY[key]
            kind = spec["kind"]
            if kind == "color":
                raw[key] = widget.text().strip()
            elif kind == "bool":
                raw[key] = widget.isChecked()
            else:
                raw[key] = widget.value()
        return template_params.normalize_params(raw)

    def result_params(self) -> dict:
        return copy.deepcopy(self._result_params or self._collect())

    def _set_widget(self, key: str, value) -> None:
        w = self._editors[key]
        w.blockSignals(True)
        try:
            kind = template_params.FIELD_BY_KEY[key]["kind"]
            if kind == "color":
                w.setText(str(value))
            elif kind == "bool":
                w.setChecked(bool(value))
            elif isinstance(w, QSpinBox):
                w.setValue(int(round(float(value))))
            else:
                w.setValue(float(value))
        finally:
            w.blockSignals(False)
        if key in self._swatches:
            self._color_text_changed(key, trigger=False)

    def _reset_defaults(self) -> None:
        self._params = template_params.default_params()
        for key, value in self._params.items():
            self._set_widget(key, value)
        self._schedule_preview(immediate=True)

    def _color_text_changed(self, key: str, trigger: bool = True) -> None:
        edit = self._editors[key]
        norm = template_params.normalize_color(edit.text(), "")
        swatch = self._swatches.get(key)
        if swatch is not None:
            if norm:
                qc = colors.ass_to_qcolor(norm)
                text_color = "#111111" if qc.lightness() > 150 else "#FFFFFF"
                swatch.setStyleSheet(
                    f"QPushButton {{ background:{qc.name()}; border:1px solid #9CA3AF;"
                    f" border-radius:6px; color:{text_color}; }}")
                swatch.setText("✓")
            else:
                swatch.setStyleSheet(
                    "QPushButton { background:#F3F4F6; border:1px dashed #9CA3AF;"
                    " border-radius:6px; color:#9CA3AF; }")
                swatch.setText("?")
        if trigger:
            self._schedule_preview()

    def _pick_color(self, key: str) -> None:
        edit = self._editors[key]
        norm = template_params.normalize_color(edit.text(), "")
        current = colors.ass_to_qcolor(norm) if norm else QColor("#FFFFFF")
        chosen = QColorDialog.getColor(current, self, "选择颜色")
        if chosen.isValid():
            edit.setText(colors.qcolor_to_ass_rgb(chosen))

    # ------------------------------------------------------------ 预览
    def _schedule_preview(self, immediate: bool = False) -> None:
        if self._closed:
            return
        if immediate:
            self._preview_timer.stop()
            self._request_preview()
        else:
            self._preview_timer.start()

    def _request_preview(self) -> None:
        if self._closed:
            return
        self._preview_seq += 1
        seq = self._preview_seq
        self._pending_preview = (
            seq, self._collect(),
            bool(self.chk_translation.isChecked()),
            bool(self.chk_multi_singer.isChecked()))
        self.preview_status.setText("正在渲染 1080p 预览（aegisub-cli → libass）…")
        self._start_preview_worker()

    def _start_preview_worker(self) -> None:
        if self._closed or self._preview_worker is not None or not self._pending_preview:
            return
        seq, style, show_trans, multi = self._pending_preview
        self._pending_preview = None
        workdir = self._preview_root / f"r{seq}"
        worker = _PreviewWorker(seq, style, show_trans, multi, workdir, self)
        worker.rendered.connect(self._on_preview_rendered)
        worker.finished.connect(worker.deleteLater)
        self._preview_worker = worker
        worker.start()

    def _on_preview_rendered(self, seq: int, path: str, error: str) -> None:
        worker = self._preview_worker
        self._preview_worker = None
        if worker is not None:
            worker.wait(1000)
        if self._closed:
            return
        if seq == self._preview_seq:
            if error or not path:
                self.preview_label.setPixmap(QPixmap())
                self.preview_label.setText(
                    "预览渲染失败（不影响保存参数）\n" + (error or "未知错误")[:500])
            else:
                pix = QPixmap(path)
                if pix.isNull():
                    self.preview_label.setText("预览图片读取失败")
                else:
                    self.preview_label.setPixmap(pix.scaled(
                        self.preview_label.size(), Qt.KeepAspectRatio,
                        Qt.SmoothTransformation))
                self.preview_status.setText(
                    f"预览已刷新（第 {seq} 次）· 1080p PlayRes · "
                    "真实 aegisub-cli + ffmpeg/libass 管线")
        # 过期的预览文件随手清掉；最新一张作为 QPixmap 已加载可删
        try:
            shutil.rmtree(self._preview_root / f"r{seq}", ignore_errors=True)
        except OSError:
            pass
        self._start_preview_worker()

    # ------------------------------------------------------------ 结束
    def _shutdown_preview(self) -> None:
        self._closed = True
        self._preview_timer.stop()
        self._pending_preview = None
        self._preview_seq += 1
        worker = self._preview_worker
        self._preview_worker = None
        if worker is not None and worker.isRunning():
            worker.wait(5000)
        shutil.rmtree(self._preview_root, ignore_errors=True)

    def accept(self) -> None:  # noqa: D401
        for key, widget in self._editors.items():
            if template_params.FIELD_BY_KEY[key]["kind"] != "color":
                continue
            if not template_params.normalize_color(widget.text(), ""):
                dialogs.show_warning(
                    self, "颜色格式无效",
                    f"「{template_params.FIELD_BY_KEY[key]['label']}」不是有效颜色。\n"
                    "请输入 #RRGGBB，或 ASS 的 &HBBGGRR&。")
                widget.setFocus()
                return
        self._result_params = self._collect()
        self._shutdown_preview()
        super().accept()

    def reject(self) -> None:  # noqa: D401
        self._shutdown_preview()
        super().reject()

    def closeEvent(self, event):  # noqa: N802
        self._shutdown_preview()
        super().closeEvent(event)
