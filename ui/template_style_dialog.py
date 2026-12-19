"""模板参数可视化编辑器 + 实时预览（1080p 基准）。

所有编辑值均按 1080p 填写；预览用真实 aegisub-cli → main.ass → ffmpeg/libass
管线渲染 1920×1080 PlayRes 的合成歌词，并按右侧宽度等比放大。
"""
from __future__ import annotations

import copy
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from core import colors, template_params, template_preview
from . import dialogs


class _WheelIgnoreMixin:
    """统一的鼠标滚轮过滤：滚轮只滚外层滚动区，绝不改数值。

    Qt 的 wheel event 在被忽略（event.ignore()）后会自动向父滚动区域传播；
    不要在这个事件里 return True（那会吞掉滚动）。
    """

    def wheelEvent(self, event):  # noqa: N802
        event.ignore()


class _SafeSpinBox(_WheelIgnoreMixin, QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)


class _SafeDoubleSpinBox(_WheelIgnoreMixin, QDoubleSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)


class _SafeComboBox(_WheelIgnoreMixin, QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)


class _PreviewCanvas(QWidget):
    """16:9 自适应预览画布：随右侧区域宽度放大，背景可切深灰/纯黑/浅灰。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._message = "正在准备 1080p 实时预览…"
        self._background = QColor("#202020")
        self.setMinimumWidth(360)
        self.setFixedHeight(self.heightForWidth(720))
        sp = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def sizeHint(self) -> QSize:
        return QSize(720, 405)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(1, int(round(width * 9 / 16)))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        wanted = self.heightForWidth(self.width())
        if wanted != self.height():
            self.setFixedHeight(wanted)

    def set_preview(self, pixmap: QPixmap) -> None:
        self._pixmap = QPixmap(pixmap)
        self._message = ""
        self.update()

    def clear_preview(self, message: str = "") -> None:
        self._pixmap = QPixmap()
        self._message = message or "正在准备 1080p 实时预览…"
        self.update()

    def set_background(self, color) -> None:
        self._background = QColor(color)
        self.update()

    def _fit_rect(self) -> QRect:
        w = max(1, min(self.width(), int(round(self.height() * 16 / 9))))
        h = max(1, int(round(w * 9 / 16)))
        return QRect((self.width() - w) // 2, (self.height() - h) // 2, w, h)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._background)
        content = self._fit_rect()
        if self._pixmap.isNull():
            painter.setPen(QColor("#C7CBD3") if self._background.lightness() < 128
                           else QColor("#3D4858"))
            painter.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap,
                             self._message)
        else:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(content, self._pixmap)
        painter.setPen(QColor("#D6DCE7") if self._background.lightness() < 128
                       else QColor("#C6CDD8"))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


class _PreviewWorker(QThread):
    rendered = Signal(int, str, str)  # seq, path, error

    def __init__(self, seq: int, style: dict, show_translation: bool,
                 multi_singer: bool, background: str, workdir: Path, parent=None):
        super().__init__(parent)
        self.seq = seq
        self.style = copy.deepcopy(style)
        self.show_translation = show_translation
        self.multi_singer = multi_singer
        self.background = background
        self.workdir = workdir

    def run(self):  # noqa: D401
        try:
            path = template_preview.render_preview(
                self.workdir, self.style,
                show_translation=self.show_translation,
                multi_singer=self.multi_singer,
                background=self.background)
            self.rendered.emit(self.seq, str(path), "")
        except Exception as exc:  # noqa: BLE001
            self.rendered.emit(self.seq, "", str(exc))


_FURI_LINK_KEYS = ("furi_shadow_bord", "furi_shadow_blur",
                   "furi_base_bord", "furi_overlay_bord")

_PAGE_CORE_KEYS = ("default_color", "furigana_offset", "base_lighten",
                   "fade_in_ms", "fade_out_ms")
_PAGE_ADVANCED_KEYS = ("intro_slices", "grad_slices", "left_edge_ratio",
                       "right_edge_ratio", "wipe_right_px", "wipe_left_px",
                       "line_scroll_px", "progress_pad_px", "secondary_color")


class TemplateStyleDialog(QDialog):
    """按 FIELD_GROUPS 自动生成的分组参数编辑器，右侧防抖实时预览。"""

    def __init__(self, initial: dict | None = None, parent=None,
                 *, auto_preview: bool = True):
        super().__init__(parent)
        self._auto_preview = bool(auto_preview)
        self.setWindowTitle("模板参数 · 1080p 基准 · 实时预览")
        self.resize(1340, 820)
        self.setMinimumSize(1080, 680)

        self._editors: dict[str, QWidget] = {}
        self._swatches: dict[str, QPushButton] = {}
        self._dynamic_checks: dict[str, QCheckBox] = {}
        self._dynamic_pairs: dict[str, str] = {}
        self._handled_field_keys: set[str] = set()
        self._furi_link_saved: dict[str, float] | None = None
        self.advanced_toggle: QPushButton | None = None
        self.advanced_body: QWidget | None = None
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

        self._wire_special_controls()
        if self._auto_preview:
            QTimer.singleShot(150, self._request_preview)

    # ------------------------------------------------------------ 分组
    def _sections_for(self, group: dict) -> list[dict]:
        """将原本一组扁平字段按实际拆解层重新分节；仅用于 UI 呈现。"""
        page = str(group.get("page") or "")
        fields = list(group.get("fields") or [])
        by_key = template_params.FIELD_BY_KEY

        def pick(prefix):
            return [f for f in fields if f["key"].startswith(prefix)]

        if page == "通用":
            core = [by_key[k] for k in _PAGE_CORE_KEYS]
            advanced = [by_key[k] for k in _PAGE_ADVANCED_KEYS]
            return [
                {"title": "核心参数", "fields": core},
                {"title": "高级参数", "fields": advanced, "collapsible": True},
            ]
        if page == "主词":
            return [
                {"title": "阴影 / 外发光层 (shadow)", "fields": pick("main_shadow_")},
                {"title": "未唱底色层 (base)", "fields": pick("main_base_")},
                {"title": "已唱扫色层 (overlay)", "fields": pick("main_overlay_")},
            ]
        if page == "注音":
            linked = [f for f in fields if f["key"] == "furi_link_main"]
            rest = [f for f in fields if f["key"] != "furi_link_main"]
            return [
                {"title": "联动开关", "fields": linked},
                {"title": "注音阴影层", "fields": [f for f in rest if f["key"].startswith("furi_shadow_")]},
                {"title": "注音未唱层", "fields": [f for f in rest if f["key"].startswith("furi_base_") and not f["key"].startswith("furi_base_trans_")]},
                {"title": "注音已唱层", "fields": [f for f in rest if f["key"].startswith("furi_overlay_")]},
                {"title": "注音翻译层", "fields": [f for f in rest if f["key"].startswith("furi_base_trans_")]},
            ]
        if page == "翻译":
            return [
                {"title": "翻译阴影层 (shadow_trans)", "fields": pick("trans_shadow_")},
                {"title": "翻译正文层 (base_trans)", "fields": pick("trans_base_")},
            ]
        if page == "开场 / 特效":
            sweep = pick("sweep_") + [by_key["sweep_ms"], by_key["hold_ms"]]
            return [
                {"title": "Intro 开场", "fields": pick("intro_")},
                {"title": "入场扫光 (sweep)", "fields": sweep},
            ]
        return [{"title": str(group.get("title") or page), "fields": fields}]

    def _build_page(self, group: dict) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
        hint = group.get("hint") or ""
        if hint:
            hint_label = QLabel(hint)
            hint_label.setWordWrap(True)
            hint_label.setStyleSheet("color:#7E8594; font-size:12px;")
            lay.addWidget(hint_label)
        for section in self._sections_for(group):
            self._add_section(lay, section)
        lay.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _add_section(self, lay, section: dict) -> None:
        card = QFrame()
        card.setObjectName("TemplateParamSection")
        card.setStyleSheet(
            "QFrame#TemplateParamSection { background:#F7F9FC; border:1px solid #E1E6EF;"
            " border-radius:10px; }"
            "QLabel#TemplateSectionTitle { font-weight:700; color:#1E2430;"
            " font-size:13px; }")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 9)
        v.setSpacing(6)
        target = v
        if section.get("collapsible"):
            btn = QPushButton("▸ 高级参数")
            btn.setCheckable(True)
            btn.setFlat(True)
            btn.setToolTip("低频/底层参数：切片数、边缘比例、wipe 余量、滚动位移、2c 兼容槽")
            btn.setStyleSheet(
                "QPushButton { text-align:left; border:none; background:transparent;"
                " font-weight:700; color:#374151; padding:2px 0; }"
                "QPushButton:hover { color:#1E5FCF; }")
            v.addWidget(btn)
            body = QWidget()
            body_lay = QVBoxLayout(body)
            body_lay.setContentsMargins(0, 0, 0, 0)
            body_lay.setSpacing(5)
            body.setVisible(False)
            v.addWidget(body)
            self.advanced_toggle = btn
            self.advanced_body = body
            target = body_lay
            btn.toggled.connect(self._toggle_advanced)
        else:
            title = QLabel(str(section.get("title") or ""))
            title.setObjectName("TemplateSectionTitle")
            title.setWordWrap(True)
            v.addWidget(title)
        for spec in section.get("fields") or []:
            self._add_field_row(target, spec)
        lay.addWidget(card)

    def _toggle_advanced(self, checked: bool) -> None:
        if self.advanced_body is not None:
            self.advanced_body.setVisible(bool(checked))
        if self.advanced_toggle is not None:
            self.advanced_toggle.setText(("▾ " if checked else "▸ ") + "高级参数")

    # ------------------------------------------------------------ 行控件
    def _add_field_row(self, lay, spec: dict) -> None:
        key = spec["key"]
        if key in self._handled_field_keys:
            return
        if key.endswith("_dynamic"):
            color_key = key[:-len("_dynamic")] + "_color"
            color_spec = template_params.FIELD_BY_KEY.get(color_key)
            if color_spec is not None and color_spec["kind"] == "color":
                row = QHBoxLayout()
                row.setSpacing(6)
                check = QCheckBox(str(spec["label"]))
                check.setChecked(bool(self._params.get(key)))
                check.setToolTip(str(spec.get("hint") or spec["label"]))
                check.setStyleSheet("font-size:12px;")
                self._editors[key] = check
                self._dynamic_checks[key] = check
                self._dynamic_pairs[key] = color_key
                self._handled_field_keys.add(color_key)
                row.addWidget(check, 1)
                row.addWidget(self._make_editor(color_spec), 0)
                lay.addLayout(row)
                check.toggled.connect(lambda _v: self._sync_dynamic_fields())
                check.toggled.connect(lambda _v: self._schedule_preview())
                return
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
            w = _SafeSpinBox()
            w.setRange(int(spec["lo"]), int(spec["hi"]))
            w.setSingleStep(max(1, int(spec.get("step") or 1)))
            if key.endswith("_ms"):
                w.setSuffix(" ms")
            w.setValue(int(round(float(value))))
            w.valueChanged.connect(lambda _v: self._schedule_preview())
            self._editors[key] = w
            return w
        w = _SafeDoubleSpinBox()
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

    def _sync_dynamic_fields(self) -> None:
        for dyn_key, color_key in self._dynamic_pairs.items():
            check = self._dynamic_checks.get(dyn_key)
            on = bool(check and check.isChecked())
            edit = self._editors.get(color_key)
            swatch = self._swatches.get(color_key)
            if isinstance(edit, QLineEdit):
                edit.setEnabled(not on)
                edit.setToolTip(
                    "当前由歌手色动态生成（grad_color / lighten_color），"
                    "取消左侧勾选后可编辑固定颜色" if on else
                    "可输入 #RRGGBB 或 ASS 颜色 &HBBGGRR&")
            if swatch is not None:
                swatch.setEnabled(not on)
                swatch.setToolTip(
                    "当前由歌手色动态生成，取消左侧勾选后可点选固定颜色" if on
                    else "点击选色")

    def _wire_special_controls(self) -> None:
        link = self._editors.get("furi_link_main")
        if link is not None:
            try:
                link.toggled.disconnect()
            except (RuntimeError, TypeError):
                pass
            link.toggled.connect(self._on_furi_link_toggled)
        self._furi_link_saved = {
            key: float(self._editors[key].value()) for key in _FURI_LINK_KEYS}
        self._sync_dynamic_fields()
        self._sync_furi_link_fields()

    def _on_furi_link_toggled(self, checked: bool) -> None:
        if checked:
            self._furi_link_saved = {
                key: float(self._editors[key].value()) for key in _FURI_LINK_KEYS}
            self._sync_furi_link_fields()
        else:
            if self._furi_link_saved:
                for key in _FURI_LINK_KEYS:
                    self._set_widget(key, self._furi_link_saved[key])
            self._furi_link_saved = None
            for key in _FURI_LINK_KEYS:
                self._editors[key].setEnabled(True)
        self._schedule_preview()

    def _sync_furi_link_fields(self) -> None:
        check = self._editors.get("furi_link_main")
        if check is None or not check.isChecked():
            return
        # 以 1080p 基准求联动值（_linked 在 scaled_params 里先于缩放执行）。
        values = template_params.scaled_params(self._collect(), 1080.0)
        for key in _FURI_LINK_KEYS:
            w = self._editors[key]
            w.blockSignals(True)
            try:
                w.setValue(round(float(values[key]), 2))
            finally:
                w.blockSignals(False)
            w.setEnabled(False)
            w.setToolTip("已开启「注音描边/模糊按比例联动主词」：自动按其比例计算并禁用")

    def _build_preview_pane(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(7)
        top = QHBoxLayout()
        title = QLabel("实时预览 · 1920×1080 PlayRes")
        title.setStyleSheet("font-weight:700; color:#1E2430;")
        top.addWidget(title)
        top.addStretch(1)
        bg_label = QLabel("背景")
        bg_label.setStyleSheet("color:#5F6673; font-size:12px;")
        top.addWidget(bg_label)
        self.cmb_preview_bg = _SafeComboBox()
        self.cmb_preview_bg.addItems(list(template_preview.PREVIEW_BACKGROUNDS))
        self.cmb_preview_bg.setCurrentText(template_preview.PREVIEW_BACKGROUND_DEFAULT)
        self.cmb_preview_bg.setFixedWidth(86)
        self.cmb_preview_bg.setToolTip("切换预览底色，检查白色描边、深色投影和外发光")
        self.cmb_preview_bg.currentTextChanged.connect(self._on_preview_background_changed)
        top.addWidget(self.cmb_preview_bg)
        col.addLayout(top)

        options = QHBoxLayout()
        self.chk_translation = QCheckBox("显示翻译行")
        self.chk_translation.setChecked(True)
        self.chk_translation.toggled.connect(lambda _v: self._schedule_preview())
        options.addWidget(self.chk_translation)
        self.chk_multi_singer = QCheckBox("多歌手渐变色（否则单歌手纯色）")
        self.chk_multi_singer.setChecked(True)
        self.chk_multi_singer.toggled.connect(lambda _v: self._schedule_preview())
        options.addWidget(self.chk_multi_singer)
        options.addStretch(1)
        col.addLayout(options)

        self.preview_canvas = _PreviewCanvas()
        self.preview_label = self.preview_canvas  # 兼容旧内部名字
        col.addWidget(self.preview_canvas)
        self.preview_status = QLabel(
            "第一行：已唱 overlay + 发光 shadow + 注音；第二行：未唱 base + 注音。"
            "把鼠标放在左侧参数上滚轮只会滚动列表，不会改数值。")
        self.preview_status.setWordWrap(True)
        self.preview_status.setStyleSheet("color:#7E8594; font-size:12px;")
        col.addWidget(self.preview_status)
        col.addStretch(1)
        return col

    def _on_preview_background_changed(self, text: str) -> None:
        hex_color = template_preview.PREVIEW_BACKGROUNDS.get(text, "202020")
        if hasattr(self, "preview_canvas"):
            self.preview_canvas.set_background("#" + hex_color)
        self._schedule_preview()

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
        self._furi_link_saved = None
        for key, value in self._params.items():
            self._set_widget(key, value)
        for key in _FURI_LINK_KEYS:
            self._editors[key].setEnabled(True)
        self._sync_dynamic_fields()
        self._sync_furi_link_fields()
        self._schedule_preview(immediate=True)

    def _color_text_changed(self, key: str, trigger: bool = True) -> None:
        edit = self._editors[key]
        norm = template_params.normalize_color(edit.text(), "")
        swatch = self._swatches.get(key)
        if swatch is not None:
            swatch.setText("")
            if norm:
                qc = colors.ass_to_qcolor(norm)
                border = "#C9CFDA" if qc.lightness() > 150 else "#8A93A0"
                swatch.setStyleSheet(
                    f"QPushButton {{ background:{qc.name()}; border:1px solid {border};"
                    " border-radius:7px; }"
                    " QPushButton:disabled { background:#E5E7EB; border:1px dashed #C5CAD3; }")
            else:
                swatch.setStyleSheet(
                    "QPushButton { background:#F3F4F6; border:1px dashed #9CA3AF;"
                    " border-radius:7px; }")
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
        self._sync_furi_link_fields()
        if not self._auto_preview:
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
            bool(self.chk_multi_singer.isChecked()),
            str(self.cmb_preview_bg.currentText()))
        self.preview_status.setText("正在渲染 1080p 预览（aegisub-cli → libass）…")
        self._start_preview_worker()

    def _start_preview_worker(self) -> None:
        if self._closed or self._preview_worker is not None or not self._pending_preview:
            return
        seq, style, show_trans, multi, background = self._pending_preview
        self._pending_preview = None
        workdir = self._preview_root / f"r{seq}"
        worker = _PreviewWorker(seq, style, show_trans, multi, background,
                                workdir, self)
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
                self.preview_canvas.clear_preview(
                    "预览渲染失败（不影响保存参数）\n" + (error or "未知错误")[:500])
                self.preview_status.setText("预览渲染失败：" + (error or "未知错误")[:500])
            else:
                pix = QPixmap(path)
                if pix.isNull():
                    self.preview_canvas.clear_preview("预览图片读取失败")
                else:
                    self.preview_canvas.set_preview(pix)
                self.preview_status.setText(
                    f"预览已刷新（第 {seq} 次）· 1080p PlayRes · 背景："
                    f"{self.cmb_preview_bg.currentText()} · "
                    "真实 aegisub-cli + ffmpeg/libass 管线")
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
