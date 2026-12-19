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
    QColorDialog, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

from core import colors, template_params, template_preview
from . import dialogs
from .miuix import MiuixCheckBox
from .widgets import Segmented, button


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


class _PreviewCanvas(QWidget):
    """16:9 自适应预览画布：随右侧区域宽度放大，背景可切深灰/纯黑/浅灰。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._message = "正在准备预览…"
        self._background = QColor("#" + template_preview.PREVIEW_BACKGROUNDS.get(
            template_preview.PREVIEW_BACKGROUND_DEFAULT, "4A4F57"))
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
                 multi_singer: bool, background: str, preview_texts: dict,
                 workdir: Path, parent=None):
        super().__init__(parent)
        self.seq = seq
        self.style = copy.deepcopy(style)
        self.show_translation = show_translation
        self.multi_singer = multi_singer
        self.background = background
        self.preview_texts = copy.deepcopy(preview_texts or {})
        self.workdir = workdir

    def run(self):  # noqa: D401
        try:
            path = template_preview.render_preview(
                self.workdir, self.style,
                show_translation=self.show_translation,
                multi_singer=self.multi_singer,
                background=self.background,
                preview_texts=self.preview_texts)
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


class TemplateStyleDialog(dialogs.MiuixDialog):
    """按 FIELD_GROUPS 自动生成的分组参数编辑器，右侧防抖实时预览。"""

    def __init__(self, initial: dict | None = None, parent=None,
                 *, auto_preview: bool = True):
        super().__init__(
            parent,
            title="模板参数（1080p 基准）",
            surface="root",
            resizable=True,
        )
        self._auto_preview = bool(auto_preview)
        self.resize(1340, 820)
        self.setMinimumSize(1080, 680)
        self._label_width = 230

        self._editors: dict[str, QWidget] = {}
        self._swatches: dict[str, QPushButton] = {}
        self._follow_checks: dict[str, MiuixCheckBox] = {}
        self._follow_pairs: dict[str, str] = {}
        self._handled_field_keys: set[str] = set()
        self._row_lead: dict[str, QWidget] = {}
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

        self._page_names = [str(g["page"]) for g in template_params.FIELD_GROUPS]
        self.page_seg = Segmented(self._page_names, self._page_names[0])
        self.page_seg.setFixedHeight(36)
        self.page_seg.changed.connect(self._switch_page)
        self.body.addWidget(self.page_seg)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.page_stack = QStackedWidget()
        self.page_stack.setFixedWidth(555)
        for group in template_params.FIELD_GROUPS:
            self.page_stack.addWidget(self._build_page(group))
        self.tabs = self.page_stack  # 兼容旧内部访问名
        self.page_stack.currentChanged.connect(self._on_page_stack_changed)
        body.addWidget(self.page_stack)
        body.addWidget(self._build_preview_pane(), 1)
        self.body.addLayout(body, 1)

        bottom = QHBoxLayout()
        self.btn_defaults = button("恢复默认参数", "Secondary")
        self.btn_defaults.setToolTip("恢复当前 1080p 模板的全部默认值（保存后生效）")
        self.btn_defaults.clicked.connect(self._reset_defaults)
        bottom.addWidget(self.btn_defaults)
        bottom.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        self.btn_save = button("保存参数", "Primary")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self.accept)
        bottom.addWidget(self.btn_save)
        self.body.addLayout(bottom)

        self._wire_special_controls()
        if self._auto_preview:
            QTimer.singleShot(150, self._request_preview)

    # ------------------------------------------------------------ 页面切换
    def _switch_page(self, name: str) -> None:
        try:
            index = self._page_names.index(name)
        except ValueError:
            return
        if self.page_stack.currentIndex() != index:
            self.page_stack.setCurrentIndex(index)

    def _on_page_stack_changed(self, index: int) -> None:
        if 0 <= index < len(self._page_names):
            name = self._page_names[index]
            if self.page_seg.current() != name:
                self.page_seg.set_current(name)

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
                {"title": "阴影 / 外发光", "fields": pick("main_shadow_")},
                {"title": "未唱底色", "fields": pick("main_base_")},
                {"title": "已唱扫色", "fields": pick("main_overlay_")},
            ]
        if page == "注音":
            linked = [f for f in fields if f["key"] == "furi_link_main"]
            rest = [f for f in fields if f["key"] != "furi_link_main"]
            return [
                {"title": "联动", "fields": linked},
                {"title": "阴影 / 外发光", "fields": [f for f in rest if f["key"].startswith("furi_shadow_")]},
                {"title": "未唱底色", "fields": [f for f in rest if f["key"].startswith("furi_base_") and not f["key"].startswith("furi_base_trans_")]},
                {"title": "已唱扫色", "fields": [f for f in rest if f["key"].startswith("furi_overlay_")]},
                {"title": "注音翻译", "fields": [f for f in rest if f["key"].startswith("furi_base_trans_")]},
            ]
        if page == "翻译":
            return [
                {"title": "阴影 / 外发光", "fields": pick("trans_shadow_")},
                {"title": "正文", "fields": pick("trans_base_")},
            ]
        if page == "开场 / 特效":
            sweep = pick("sweep_") + [by_key["sweep_ms"], by_key["hold_ms"]]
            return [
                {"title": "Intro", "fields": pick("intro_")},
                {"title": "入场扫光", "fields": sweep},
            ]
        return [{"title": str(group.get("title") or page), "fields": fields}]

    def _build_page(self, group: dict) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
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
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        grid.setColumnMinimumWidth(0, self._label_width)
        grid.setColumnStretch(1, 1)
        target.addLayout(grid)
        row = 0
        for spec in section.get("fields") or []:
            row = self._add_field_row(grid, row, spec)
        lay.addWidget(card)

    def _toggle_advanced(self, checked: bool) -> None:
        if self.advanced_body is not None:
            self.advanced_body.setVisible(bool(checked))
        if self.advanced_toggle is not None:
            self.advanced_toggle.setText(("▾ " if checked else "▸ ") + "高级参数")

    # ------------------------------------------------------------ 行控件
    def _add_field_row(self, grid: QGridLayout, row: int, spec: dict) -> int:
        key = spec["key"]
        if key in self._handled_field_keys:
            return row
        if key.endswith("_color"):
            follow_key = key[:-len("_color")] + "_follow_singer"
            follow_spec = template_params.FIELD_BY_KEY.get(follow_key)
            if (follow_spec is not None and follow_spec["kind"] == "bool"
                    and follow_key not in self._handled_field_keys):
                return self._add_follow_row(grid, row, spec, follow_spec)
        if key.endswith("_follow_singer"):
            color_key = key[:-len("_follow_singer")] + "_color"
            color_spec = template_params.FIELD_BY_KEY.get(color_key)
            if color_spec is not None and color_key not in self._handled_field_keys:
                return self._add_follow_row(grid, row, color_spec, spec)
            return row
        label = QLabel(str(spec["label"]))
        label.setWordWrap(True)
        label.setFixedWidth(self._label_width)
        label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        label.setToolTip(str(spec.get("hint") or ""))
        self._row_lead[key] = label
        grid.addWidget(label, row, 0, Qt.AlignVCenter | Qt.AlignLeft)
        grid.addWidget(self._make_editor(spec), row, 1)
        return row + 1

    def _add_follow_row(self, grid: QGridLayout, row: int, color_spec: dict,
                        follow_spec: dict) -> int:
        """1c/3c 颜色行：左列 [1c 填充色 ☑ 跟随歌手色] → 输入列始终同 x 对齐。"""
        color_key = color_spec["key"]
        follow_key = follow_spec["key"]
        lead = QWidget()
        h = QHBoxLayout(lead)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        label = QLabel(str(color_spec["label"]))
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        label.setToolTip(str(color_spec.get("hint") or ""))
        check = MiuixCheckBox(str(follow_spec["label"]))
        check.setChecked(bool(self._params.get(follow_key)))
        check.setStyleSheet("font-size:12px;")
        check.setToolTip(str(follow_spec.get("hint") or follow_spec["label"]))
        h.addWidget(label)
        h.addWidget(check)
        h.addStretch(1)
        lead.setFixedWidth(self._label_width)
        self._row_lead[color_key] = lead
        self._editors[follow_key] = check
        self._follow_checks[follow_key] = check
        self._follow_pairs[follow_key] = color_key
        self._handled_field_keys.update((color_key, follow_key))
        grid.addWidget(lead, row, 0, Qt.AlignVCenter | Qt.AlignLeft)
        grid.addWidget(self._make_editor(color_spec), row, 1)
        check.toggled.connect(lambda _v: self._sync_follow_fields())
        check.toggled.connect(lambda _v: self._schedule_preview())
        return row + 1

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
            w = MiuixCheckBox("启用")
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

    def _sync_follow_fields(self) -> None:
        for follow_key, color_key in self._follow_pairs.items():
            check = self._follow_checks.get(follow_key)
            on = bool(check and check.isChecked())
            edit = self._editors.get(color_key)
            swatch = self._swatches.get(color_key)
            if isinstance(edit, QLineEdit):
                edit.setEnabled(not on)
                edit.setToolTip(
                    "当前由歌手色动态生成（grad_color / lighten_color），"
                    "取消勾选后可编辑固定颜色" if on else
                    "可输入 #RRGGBB 或 ASS 颜色 &HBBGGRR&")
            if swatch is not None:
                swatch.setEnabled(not on)
                swatch.setToolTip(
                    "当前由歌手色动态生成，取消勾选后可点选固定颜色" if on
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
        self._sync_follow_fields()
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

    def _build_preview_pane(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.verticalScrollBar().setSingleStep(24)
        self.preview_scroll = scroll

        panel = QWidget()
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 8, 0)
        col.setSpacing(7)

        top = QHBoxLayout()
        title = QLabel("实时预览")
        title.setStyleSheet("font-weight:700; color:#1E2430;")
        top.addWidget(title)
        top.addStretch(1)
        bg_label = QLabel("背景")
        bg_label.setStyleSheet("color:#5F6673; font-size:12px;")
        top.addWidget(bg_label)
        self.bg_seg = Segmented(list(template_preview.PREVIEW_BACKGROUNDS),
                                template_preview.PREVIEW_BACKGROUND_DEFAULT)
        self.bg_seg.setFixedHeight(32)
        self.bg_seg.setToolTip("切换预览底色，检查白色描边、深色投影和外发光")
        self.bg_seg.changed.connect(self._on_preview_background_changed)
        top.addWidget(self.bg_seg)
        col.addLayout(top)

        options = QHBoxLayout()
        self.chk_translation = MiuixCheckBox("显示翻译行")
        self.chk_translation.setChecked(True)
        self.chk_translation.toggled.connect(lambda _v: self._schedule_preview())
        options.addWidget(self.chk_translation)
        self.chk_multi_singer = MiuixCheckBox("多歌手渐变色")
        self.chk_multi_singer.setChecked(True)
        self.chk_multi_singer.toggled.connect(lambda _v: self._schedule_preview())
        options.addWidget(self.chk_multi_singer)
        options.addStretch(1)
        col.addLayout(options)

        self.preview_canvas = _PreviewCanvas()
        self.preview_label = self.preview_canvas  # 兼容旧内部名字
        col.addWidget(self.preview_canvas)

        text_title = QLabel("预览文本")
        text_title.setStyleSheet("font-weight:700; color:#1E2430;")
        col.addWidget(text_title)
        text_grid = QGridLayout()
        text_grid.setContentsMargins(0, 0, 0, 0)
        text_grid.setHorizontalSpacing(8)
        text_grid.setVerticalSpacing(4)
        self.preview_text_edits: dict[str, QLineEdit] = {}
        fields = (("line1_main", "第一行主词"),
                  ("line1_translation", "第一行翻译"),
                  ("line2_main", "第二行主词"),
                  ("line2_translation", "第二行翻译"))
        for idx, (key, label_text) in enumerate(fields):
            lbl = QLabel(label_text)
            lbl.setFixedWidth(82)
            lbl.setStyleSheet("color:#5F6673; font-size:12px;")
            edit = QLineEdit(str(template_preview.DEFAULT_PREVIEW_TEXTS[key]))
            edit.setPlaceholderText(label_text)
            edit.textChanged.connect(lambda _t: self._schedule_preview())
            self.preview_text_edits[key] = edit
            text_grid.addWidget(lbl, idx, 0, Qt.AlignVCenter)
            text_grid.addWidget(edit, idx, 1)
        text_grid.setColumnStretch(1, 1)
        col.addLayout(text_grid)
        col.addStretch(1)
        scroll.setWidget(panel)
        return scroll

    def _on_preview_background_changed(self, text: str) -> None:
        hex_color = template_preview.PREVIEW_BACKGROUNDS.get(
            text, template_preview.PREVIEW_BACKGROUNDS[template_preview.PREVIEW_BACKGROUND_DEFAULT])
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
        self._sync_follow_fields()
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
            str(self.bg_seg.current()),
            self._preview_texts())
        self._start_preview_worker()

    def _preview_texts(self) -> dict:
        return {key: edit.text() for key, edit in self.preview_text_edits.items()}

    def _start_preview_worker(self) -> None:
        if self._closed or self._preview_worker is not None or not self._pending_preview:
            return
        seq, style, show_trans, multi, background, preview_texts = self._pending_preview
        self._pending_preview = None
        workdir = self._preview_root / f"r{seq}"
        worker = _PreviewWorker(seq, style, show_trans, multi, background,
                                preview_texts, workdir, self)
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
            else:
                pix = QPixmap(path)
                if pix.isNull():
                    self.preview_canvas.clear_preview("预览图片读取失败")
                else:
                    self.preview_canvas.set_preview(pix)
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