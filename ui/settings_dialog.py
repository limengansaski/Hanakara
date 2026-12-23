"""全局设置窗口：左侧边栏导航 + 轨道绑定卡片 + 模板默认参数 + 分类样式库管理。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from core import (
    assfile, colors, lyric_search, projects, render as render_core, settings,
    singers, styles as style_lib, template_params,
)
from . import dialogs
from .color_picker import ColorPickerDialog
from .miuix import MiuixCheckBox, MiuixComboBox, MiuixSpinBox
from .theme import C
from .widgets import Card, Segmented, button

_NONE_TRANS = "无"
_MODE_BADGE_SINGLE = "单行"
_MODE_BADGE_DUAL = "双行交错"


class _FlowLayout(QLayout):
    """自动换行的流式布局，用于左右自适应宽度的胶囊标签。"""

    def __init__(self, parent=None, margin: int = 0, hspacing: int = 8, vspacing: int = 8):
        super().__init__(parent)
        self._items: list = []
        self._hspace = hspacing
        self._vspace = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0
        for item in self._items:
            sz = item.sizeHint()
            nxt_x = x + sz.width() + self._hspace
            if nxt_x - self._hspace > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._vspace
                nxt_x = x + sz.width() + self._hspace
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = nxt_x
            line_h = max(line_h, sz.height())
        return y + line_h - rect.y() + m.bottom()


def _collect_style_names(extra: list[str] | None = None) -> list[str]:
    seen: set[str] = set()
    names: list[str] = []

    def add(name: str) -> None:
        clean = str(name or "").strip()
        if not clean or clean in seen or clean.endswith("-furigana"):
            return
        seen.add(clean)
        names.append(clean)

    for item in extra or []:
        add(item)

    tpl_path = Path(__file__).resolve().parent.parent / "resources" / "template_k1k2.ass"
    if tpl_path.is_file():
        try:
            doc = assfile.load(tpl_path)
            for st in doc.styles:
                add(st.name)
        except Exception:  # noqa: BLE001
            pass

    try:
        for st in style_lib.load():
            add(st.get("Name") or "")
    except Exception:  # noqa: BLE001
        pass

    for fallback in ("K1", "K2", "K3", "K4", "和声", "K1翻译", "K2翻译",
                     "K3翻译", "K4翻译", "和声翻译", "Default"):
        add(fallback)
    return names


def _default_style(name: str = "新样式") -> dict:
    values = {key: "0" for key in assfile.STYLE_FIELDS}
    values.update({
        "Name": name, "Fontname": "Arial", "Fontsize": "48",
        "PrimaryColour": "&H00FFFFFF&", "SecondaryColour": "&H000000FF&",
        "OutlineColour": "&H00000000&", "BackColour": "&H80000000&",
        "Bold": "0", "Italic": "0", "Underline": "0", "StrikeOut": "0",
        "ScaleX": "100", "ScaleY": "100", "Spacing": "0",
        "Outline": "2", "Shadow": "2", "Alignment": "2",
        "MarginL": "10", "MarginR": "10", "MarginV": "10",
        "BorderStyle": "1", "Encoding": "1",
    })
    return values


def _swatch_icon(ass_color: str) -> QIcon:
    pm = QPixmap(12, 12)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = colors.ass_to_qcolor(ass_color or "&H00FFFFFF&")
    p.setBrush(c)
    p.setPen(QColor("#9AA0AB"))
    p.drawEllipse(1, 1, 10, 10)
    p.end()
    return QIcon(pm)


class _NavItem(QFrame):
    clicked = Signal(int)

    def __init__(self, index: int, title: str, desc: str):
        super().__init__()
        self.index = index
        self.setObjectName("StepItem")
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty("active", False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(2)

        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("StepTitle")
        self.desc_lbl = QLabel(desc)
        self.desc_lbl.setObjectName("StepDesc")
        lay.addWidget(self.title_lbl)
        lay.addWidget(self.desc_lbl)

    def set_active(self, active: bool) -> None:
        self.setProperty("active", bool(active))
        self.style().unpolish(self)
        self.style().polish(self)
        self.title_lbl.setStyleSheet(
            f"color:{C['accent'] if active else '#2A2F3A'}; font-size:13.5px; font-weight:600;")

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.index)
        super().mouseReleaseEvent(event)


def _singer_swatch_icon(ass_color: str) -> QIcon:
    pm = QPixmap(14, 14)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(colors.ass_to_qcolor(ass_color))
    p.setPen(QColor("#8A909C"))
    p.drawEllipse(1, 1, 11, 11)
    p.end()
    return QIcon(pm)


class _ManualSingerImportDialog(dialogs.MiuixDialog):
    """手动批量导入歌手数据弹窗：支持复制 AI 整理提示词与 JSON/逐行双格式解析。"""

    def __init__(self, parent=None):
        super().__init__(
            parent,
            title="手动导入歌手数据",
            surface="root",
            resizable=True,
        )
        self.resize(680, 520)
        self.stats: tuple[int, int] = (0, 0)
        self._build_ui()

    def _build_ui(self) -> None:
        tip_row = QHBoxLayout()
        tip_row.setSpacing(8)
        desc = QLabel("粘贴 JSON 数组（与 singers.json 格式一致）或逐行文本，点击「复制 AI 整理提示词」可让任意 AI 自动整理。")
        desc.setWordWrap(True)
        desc.setStyleSheet("color:#5F6673; font-size:12px;")
        tip_row.addWidget(desc, 1)
        self.btn_copy_prompt = button("复制 AI 整理提示词", "Secondary")
        self.btn_copy_prompt.clicked.connect(self._copy_prompt)
        tip_row.addWidget(self.btn_copy_prompt)
        self.body.addLayout(tip_row)

        self.edit_input = QPlainTextEdit()
        self.edit_input.setPlaceholderText(
            '支持两种格式：\n'
            '1) JSON 数组（推荐，可直接粘贴 AI 输出）：\n'
            '[\n  {"name": "星街すいせい", "aliases": ["星街彗星", "Suisei"], "primary": "#7BACCE"}\n]\n\n'
            '2) 逐行格式（名字 | 别名1, 别名2 | #RRGGBB）：\n'
            'AZKi | アズキ | #FA3689'
        )
        self.edit_input.textChanged.connect(self._refresh_preview)
        self.body.addWidget(self.edit_input, 1)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(10)
        lb_mode = QLabel("导入策略")
        lb_mode.setObjectName("FieldLabel")
        self.cmb_mode = MiuixComboBox()
        self.cmb_mode.addItem("合并（新增并更新同名歌手）", "merge")
        self.cmb_mode.addItem("仅新增（跳过已有歌手）", "add_only")
        self.cmb_mode.addItem("覆盖全部（替换全局库）", "replace")
        self.cmb_mode.setFixedWidth(220)
        self.lbl_status = QLabel("等待输入歌手数据…")
        self.lbl_status.setStyleSheet("color:#7E8594; font-size:12px;")
        opt_row.addWidget(lb_mode)
        opt_row.addWidget(self.cmb_mode)
        opt_row.addWidget(self.lbl_status, 1)
        self.body.addLayout(opt_row)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        btns.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_import = button("确认导入", "Primary")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_import.clicked.connect(self._on_import)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_import)
        self.body.addLayout(btns)

    def _copy_prompt(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(singers.AI_IMPORT_PROMPT)
        self.lbl_status.setStyleSheet("color:#128A5B; font-size:12px;")
        self.lbl_status.setText("✓ 已复制 AI 整理提示词到剪贴板，发送给 AI 整理后直接粘贴到上方即可")

    def _refresh_preview(self) -> None:
        raw = self.edit_input.toPlainText().strip()
        if not raw:
            self.lbl_status.setStyleSheet("color:#7E8594; font-size:12px;")
            self.lbl_status.setText("等待输入歌手数据…")
            return
        recs, warns = singers.parse_manual_import(raw)
        if recs:
            self.lbl_status.setStyleSheet("color:#128A5B; font-size:12px;")
            extra = f"（{len(warns)} 条警告）" if warns else ""
            self.lbl_status.setText(f"已识别 {len(recs)} 位歌手{extra}")
        else:
            self.lbl_status.setStyleSheet("color:#C93A3F; font-size:12px;")
            self.lbl_status.setText(warns[0] if warns else "未识别到有效歌手数据")

    def _on_import(self) -> None:
        recs, warns = singers.parse_manual_import(self.edit_input.toPlainText())
        if not recs:
            dialogs.show_warning(
                self, "手动导入歌手", warns[0] if warns else "请输入有效的歌手数据",
            )
            return
        mode = str(self.cmb_mode.currentData() or "merge")
        if mode == "replace" and not dialogs.ask_confirm(
                self, "覆盖全部", "确定用本次导入的数据替换当前全局歌手库吗？",
                ok_text="覆盖", danger=True):
            return
        self.stats = singers.merge_records(recs, mode=mode)
        self.accept()


class SettingsDialog(dialogs.MiuixDialog):
    def __init__(self, parent=None, initial_tab: str = "general",
                 available_styles: list[str] | None = None,
                 template_path: str | Path | None = None,
                 translation_speed: int = 3):
        super().__init__(
            parent,
            title="设置",
            surface="root",
            resizable=True,
        )
        self.resize(1040, 680)
        self.setMinimumSize(900, 560)
        self.saved = False
        self.styles_changed = False
        self._extra_styles = list(available_styles or [])
        self._preview_template_path = str(template_path) if template_path else ""
        self._preview_translation_speed = max(1, min(50, int(translation_speed or 3)))
        self._style_names = _collect_style_names(self._extra_styles)
        self._rule_rows: list[dict] = []
        self._pending_removed_styles: set[str] = set()
        self.library_name = ""
        self.library: list[dict] = []
        self._lib_domain = "歌词样式"
        self._lib_category = "全部"

        self._tab_map = {
            "general": 0,
            "lyric_search": 1,
            "styles": 2, "bindings": 2, "functional": 2, "params": 2,
            "singers": 3,
            "render": 4,
            "storage": 5,
        }
        self._build_content()
        self._load_from_settings()
        self._reload_libraries()
        self.set_section(self._tab_map.get(initial_tab, 0))
        if initial_tab in ("styles", "bindings", "functional", "params"):
            sub_map = {
                "styles": "歌词样式组",
                "bindings": "歌词样式组",
                "functional": "功能性样式",
                "params": "模板参数",
            }
            self.set_style_subtab(sub_map[initial_tab])

    # ------------------------------------------------------------------ UI
    def _build_content(self) -> None:
        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(12)

        # 左侧边栏
        sidebar = QWidget()
        sidebar.setFixedWidth(196)
        side_lay = QVBoxLayout(sidebar)
        side_lay.setContentsMargins(2, 2, 2, 2)
        side_lay.setSpacing(6)

        self.nav_items: list[_NavItem] = []
        items = [
            ("常规与硬件", "人声分离、GPU、注音与打轴"),
            ("① 歌词搜索", "搜索平台、过滤与导入"),
            ("⑤ 样式与模板", "样式库、轨道绑定与模板参数"),
            ("歌手管理", "全局歌手库、配色与批量导入"),
            ("⑥ 压制与导出", "默认编码器与快捷标签管理"),
            ("存储管理", "工程占用、缓存清理与自动瘦身"),
        ]
        for idx, (title, desc) in enumerate(items):
            nav = _NavItem(idx, title, desc)
            nav.clicked.connect(self.set_section)
            self.nav_items.append(nav)
            side_lay.addWidget(nav)
        side_lay.addStretch(1)

        cfg_hint = QLabel(f"配置文件：{settings.SETTINGS_PATH.name}")
        cfg_hint.setToolTip(str(settings.SETTINGS_PATH))
        cfg_hint.setStyleSheet("color:#9AA0AB; font-size:11px; padding:4px 8px;")
        side_lay.addWidget(cfg_hint)
        main_row.addWidget(sidebar)

        # 右侧内容区
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_general_page())
        self.stack.addWidget(self._build_lyric_search_page())
        self.stack.addWidget(self._build_styles_and_template_page())
        self.stack.addWidget(self._build_singers_page())
        self.stack.addWidget(self._build_render_page())
        self.stack.addWidget(self._build_storage_page())
        main_row.addWidget(self.stack, 1)
        self.body.addLayout(main_row, 1)

        # 底部操作栏
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        hint = QLabel("除样式库即时保存外，其余设置点击「保存设置」生效。")
        hint.setStyleSheet("color:#7E8594; font-size:12px;")
        bottom.addWidget(hint)
        bottom.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_save = button("保存设置", "Primary")
        self.btn_save.setDefault(True)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save.clicked.connect(self._save_and_close)
        bottom.addWidget(self.btn_cancel)
        bottom.addWidget(self.btn_save)
        self.body.addLayout(bottom)

    def set_section(self, index: int) -> None:
        idx = max(0, min(int(index), len(self.nav_items) - 1))
        self.stack.setCurrentIndex(idx)
        for i, item in enumerate(self.nav_items):
            item.set_active(i == idx)

    def set_style_subtab(self, name: str) -> None:
        if hasattr(self, "style_tpl_seg"):
            self.style_tpl_seg.set_current(name, emit=True)

    def _build_styles_and_template_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.style_tpl_seg = Segmented(["歌词样式组", "功能性样式", "模板参数"], "歌词样式组")
        self.style_tpl_stack = QStackedWidget()
        self.style_tpl_stack.addWidget(self._build_groups_page())
        self.style_tpl_stack.addWidget(self._build_functional_styles_page())
        self.style_tpl_stack.addWidget(self._build_params_page())
        self.style_tpl_seg.changed.connect(
            lambda v: self.style_tpl_stack.setCurrentIndex(
                0 if v == "歌词样式组" else (1 if v == "功能性样式" else 2)
            )
        )
        top.addWidget(self.style_tpl_seg)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addWidget(self.style_tpl_stack, 1)
        return page

    # -------------------------------------------------------- 常规与硬件
    @staticmethod
    def _set_combo_data(combo: MiuixComboBox, value) -> None:
        for idx in range(combo.count()):
            if combo.itemData(idx) == value:
                combo.setCurrentIndex(idx)
                return

    def _build_general_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")

        container = QWidget()
        container.setObjectName("SettingsScrollBody")
        container.setStyleSheet("#SettingsScrollBody { background:transparent; }")
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        wf_card = Card("项目与工作流")
        self.chk_auto_sep = MiuixCheckBox("新建 / 打开项目时自动后台剥离人声与伴奏")
        wf_card.v.addWidget(self.chk_auto_sep)
        sep_hint = QLabel("关闭后进入工程不会自动触发伴奏分离，可随时在 ③「自动打轴」或 ⑥「压制导出」手动点击分离。")
        sep_hint.setWordWrap(True)
        sep_hint.setStyleSheet("color:#7E8594; font-size:11.5px; padding-left:24px;")
        wf_card.v.addWidget(sep_hint)

        self.chk_auto_singer = MiuixCheckBox("新建项目时自动匹配歌手配色")
        wf_card.v.addWidget(self.chk_auto_singer)

        wf_grid = QGridLayout()
        wf_grid.setHorizontalSpacing(14)
        wf_grid.setVerticalSpacing(10)
        lbl_read = QLabel("默认注音模式")
        lbl_read.setObjectName("FieldLabel")
        self.cmb_reading_mode = MiuixComboBox()
        self.cmb_reading_mode.addItem("本地离线", "local")
        self.cmb_reading_mode.addItem("在线大模型", "online")
        self.cmb_reading_mode.setFixedWidth(210)
        wf_grid.addWidget(lbl_read, 0, 0)
        wf_grid.addWidget(self.cmb_reading_mode, 0, 1, Qt.AlignLeft)

        lbl_align = QLabel("默认自动打轴引擎")
        lbl_align.setObjectName("FieldLabel")
        self.cmb_align_engine = MiuixComboBox()
        self.cmb_align_engine.addItem("MiliKara", "milikara")
        self.cmb_align_engine.addItem("FA-Kara", "fa_kara")
        self.cmb_align_engine.setFixedWidth(210)
        wf_grid.addWidget(lbl_align, 1, 0)
        wf_grid.addWidget(self.cmb_align_engine, 1, 1, Qt.AlignLeft)
        wf_grid.setColumnStretch(1, 1)
        wf_card.v.addLayout(wf_grid)
        lay.addWidget(wf_card)

        hw_card = Card("硬件与 GPU 加速")
        hw_grid = QGridLayout()
        hw_grid.setHorizontalSpacing(14)
        hw_grid.setVerticalSpacing(10)

        lbl_gpu = QLabel("默认 GPU / 运算设备")
        lbl_gpu.setObjectName("FieldLabel")
        gpu_row = QHBoxLayout()
        gpu_row.setSpacing(8)
        self.cmb_gpu_device = MiuixComboBox()
        self.cmb_gpu_device.setMinimumWidth(260)
        self.btn_refresh_gpu = button("刷新设备", "Ghost")
        self.btn_refresh_gpu.clicked.connect(self._refresh_gpu_devices)
        gpu_row.addWidget(self.cmb_gpu_device)
        gpu_row.addWidget(self.btn_refresh_gpu)
        gpu_row.addStretch(1)
        hw_grid.addWidget(lbl_gpu, 0, 0)
        hw_grid.addLayout(gpu_row, 0, 1)

        lbl_dec = QLabel("视频硬件解码")
        lbl_dec.setObjectName("FieldLabel")
        self.cmb_decode = MiuixComboBox()
        self.cmb_decode.addItem("硬件解码：CUDA / D3D11", "hw")
        self.cmb_decode.addItem("CPU 软件解码", "sw")
        self.cmb_decode.setFixedWidth(220)
        hw_grid.addWidget(lbl_dec, 1, 0)
        hw_grid.addWidget(self.cmb_decode, 1, 1, Qt.AlignLeft)
        hw_grid.setColumnStretch(1, 1)
        hw_card.v.addLayout(hw_grid)

        hw_hint = QLabel("作用范围：压制、解码、打轴和人声分离。选择「仅 CPU」会禁用 GPU 加速。")
        hw_hint.setWordWrap(True)
        hw_hint.setStyleSheet("color:#7E8594; font-size:11.5px;")
        hw_card.v.addWidget(hw_hint)
        lay.addWidget(hw_card)
        lay.addStretch(1)

        self._populate_gpu_combo("auto", force=False)
        scroll.setWidget(container)
        return scroll

    def _populate_gpu_combo(self, selected: str | None = None, *, force: bool = False) -> None:
        cur = selected if selected is not None else (self.cmb_gpu_device.currentData() or "auto")
        gpus = settings.detect_gpus(force=force)
        vendor_tags = {"nvidia": "NVIDIA", "amd": "AMD", "intel": "Intel"}
        self.cmb_gpu_device.blockSignals(True)
        self.cmb_gpu_device.clear()
        self.cmb_gpu_device.addItem("自动选择", "auto")
        seen_ids: set[str] = set()
        for item in gpus:
            gid = str(item.get("id") or "").strip()
            vendor = str(item.get("vendor") or "nvidia").strip().lower()
            idx = str(item.get("index") or gid).strip()
            name = str(item.get("name") or f"GPU #{idx}").strip()
            if gid and gid not in seen_ids:
                seen_ids.add(gid)
                prefix = vendor_tags.get(vendor, vendor.upper())
                self.cmb_gpu_device.addItem(f"{prefix} #{idx} · {name}", gid)
        cur_vendor, cur_idx = settings.parse_gpu_device(str(cur))
        if cur_vendor in ("nvidia", "amd", "intel") and str(cur) not in seen_ids:
            prefix = vendor_tags.get(cur_vendor, cur_vendor.upper())
            self.cmb_gpu_device.addItem(f"{prefix} #{cur_idx}，已配置", str(cur))
        self.cmb_gpu_device.addItem("仅 CPU", "cpu")
        self._set_combo_data(self.cmb_gpu_device, cur)
        self.cmb_gpu_device.blockSignals(False)

    def _refresh_gpu_devices(self) -> None:
        self._populate_gpu_combo(force=True)

    # -------------------------------------------------------- ⑤-1: 歌词样式组
    def _build_groups_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        card = Card("歌词样式组")
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("可用样式库"))
        self.lib_combo = MiuixComboBox()
        self.lib_combo.setMinimumWidth(180)
        self.lib_combo.currentTextChanged.connect(self._on_library_changed)
        top.addWidget(self.lib_combo, 1)
        self.btn_lib_new = button("新建库", "Secondary")
        self.btn_lib_del = button("删除库", "Secondary")
        self.btn_add_group = button("＋ 新建样式组", "Primary")
        self.btn_reset_rules = button("恢复默认", "Ghost")
        self.btn_lib_new.clicked.connect(self._new_library)
        self.btn_lib_del.clicked.connect(self._delete_library)
        self.btn_add_group.clicked.connect(self._add_group_card_via_creator)
        self.btn_reset_rules.clicked.connect(self._reset_bindings)
        top.addWidget(self.btn_lib_new)
        top.addWidget(self.btn_lib_del)
        top.addWidget(self.btn_add_group)
        top.addWidget(self.btn_reset_rules)
        card.v.addLayout(top)

        self.groups_scroll = QScrollArea()
        self.groups_scroll.setWidgetResizable(True)
        self.groups_scroll.setFrameShape(QFrame.NoFrame)
        self.groups_host = QWidget()
        self.groups_lay = QVBoxLayout(self.groups_host)
        self.groups_lay.setContentsMargins(0, 2, 4, 2)
        self.groups_lay.setSpacing(10)
        self.groups_lay.addStretch(1)
        self.groups_scroll.setWidget(self.groups_host)
        card.v.addWidget(self.groups_scroll, 1)

        lay.addWidget(card, 1)
        return page

    def _populate_bindings_cards(self, rules: dict[str, dict]) -> None:
        while self._rule_rows:
            row = self._rule_rows.pop()
            w = row["card"]
            self.groups_lay.removeWidget(w)
            w.setParent(None)
            w.deleteLater()

        ordered_keys: list[str] = []
        if "主词" in rules:
            ordered_keys.append("主词")
        for k in rules:
            if k not in ordered_keys and k != "__default__":
                ordered_keys.append(k)
        for key in ordered_keys:
            self._append_group_card(key, rules[key])

    def _append_group_card(self, key: str, rule: dict) -> dict:
        is_locked = key == "主词"

        box = QFrame()
        box.setObjectName("RuleSubCard")
        box.setStyleSheet(
            "QFrame#RuleSubCard { background:#F6F7FA; border:1px solid #ECEEF3;"
            " border-radius:14px; }")
        vl = QVBoxLayout(box)
        vl.setContentsMargins(14, 10, 14, 12)
        vl.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)

        name_edit = QLineEdit(key)
        name_edit.setFixedSize(176, 30)
        name_edit.setProperty("rule_key", key)
        if is_locked:
            name_edit.setReadOnly(True)
            name_edit.setStyleSheet(
                "QLineEdit { background:#EAECEF; border:none; border-radius:9px;"
                " padding:0 10px; color:#3A4250; font-weight:600; font-size:12.5px; }")
        else:
            name_edit.setPlaceholderText("输入歌词组名称")
            name_edit.setStyleSheet(
                "QLineEdit { background:#FFFFFF; border:1px solid #E2E6EE; border-radius:9px;"
                " padding:0 10px; color:#1E2430; font-size:12.5px; }")
        top_row.addWidget(name_edit)

        is_single = rule.get("mode") == "single"
        mode_badge = QLabel(_MODE_BADGE_SINGLE if is_single else _MODE_BADGE_DUAL)
        mode_badge.setStyleSheet(
            "background:#EEF4FF; color:#2B63D9; border-radius:7px;"
            " padding:3px 9px; font-size:11.5px; font-weight:600;")
        top_row.addWidget(mode_badge)

        chk_cd = MiuixCheckBox("生成 Intro 倒计时")
        chk_cd.setChecked(bool(rule.get("countdown", False)))
        top_row.addWidget(chk_cd)
        top_row.addStretch(1)

        btn_edit = button("编辑整组", "Secondary")
        btn_edit.setFixedHeight(28)
        top_row.addWidget(btn_edit)

        btn_del = None
        if not is_locked:
            btn_del = QPushButton("删除")
            btn_del.setCursor(Qt.PointingHandCursor)
            btn_del.setFixedSize(54, 28)
            btn_del.setStyleSheet(
                "QPushButton { background:#FFF0F0; color:#C93A3F; border:none;"
                " border-radius:8px; font-size:11.5px; font-weight:600; }"
                "QPushButton:hover { background:#FFE0E0; }")
            top_row.addWidget(btn_del)

        vl.addLayout(top_row)

        rec = {
            "card": box, "rule_key": key, "name_edit": name_edit,
            "mode_badge": mode_badge, "chk_cd": chk_cd,
            "rule": copy.deepcopy(rule),
        }
        self._rule_rows.append(rec)
        self.groups_lay.insertWidget(max(0, self.groups_lay.count() - 1), box)

        btn_edit.clicked.connect(lambda _=False, r=rec: self._edit_group_card(r))
        if btn_del is not None:
            btn_del.clicked.connect(lambda _=False, r=rec: self._remove_rule_row(r))
        return rec

    def _refresh_group_badges(self) -> None:
        for rec in self._rule_rows:
            rule = rec["rule"]
            rec["mode_badge"].setText(
                _MODE_BADGE_SINGLE if rule.get("mode") == "single" else _MODE_BADGE_DUAL)

    def _upsert_styles_into_library(self, styles_list: list[dict]) -> None:
        pos = {str(s.get("Name") or "").strip(): i for i, s in enumerate(self.library)}
        for vals in styles_list:
            nm = str(vals.get("Name") or "").strip()
            if not nm:
                continue
            cleaned = {k: str(vals.get(k, "0")) for k in assfile.STYLE_FIELDS}
            cleaned["Name"] = nm
            if nm in pos:
                self.library[pos[nm]] = cleaned
            else:
                self.library.append(cleaned)
                pos[nm] = len(self.library) - 1
        self._save_library()

    def _edit_group_card(self, rec: dict) -> None:
        from .style_creator import StyleCreatorDialog  # noqa: PLC0415

        by_name = {str(s.get("Name") or "").strip(): s for s in self.library if str(s.get("Name") or "").strip()}
        rule = rec["rule"]
        track_label = rec["name_edit"].text().strip() or rec["rule_key"]
        dlg = StyleCreatorDialog(
            existing_names=set(by_name.keys()),
            base_main=by_name.get("K1"),
            base_trans=by_name.get("K1翻译"),
            template_path=self._preview_template_path or None,
            translation_speed=self._preview_translation_speed,
            edit_group={
                "track_name": track_label,
                "mode": rule.get("mode", "dual"),
                "styles": list(rule.get("styles") or []),
                "no_trans_styles": list(rule.get("no_trans_styles") or []),
                "style_map": by_name,
            },
            parent=self,
        )
        if not dlg.exec():
            return
        created = dlg.result_styles()
        if not created:
            return
        self._upsert_styles_into_library(created)
        no_trans_names = [v["Name"] for v in created if v["Name"].endswith("无翻译")]
        main_names = [
            v["Name"] for v in created
            if not v["Name"].endswith("翻译") and not v["Name"].endswith("无翻译")
        ]
        rule["mode"] = "dual" if len(main_names) >= 2 else "single"
        rule["styles"] = main_names
        rule["trans_styles"] = [settings.derive_translation_style(s) for s in main_names]
        rule["no_trans_styles"] = no_trans_names if no_trans_names else main_names
        self._refresh_group_badges()

    def _add_group_card_via_creator(self) -> None:
        from .style_creator import StyleCreatorDialog  # noqa: PLC0415

        by_name = {str(s.get("Name") or "").strip(): s for s in self.library if str(s.get("Name") or "").strip()}
        dlg = StyleCreatorDialog(
            existing_names=set(by_name.keys()),
            base_main=by_name.get("K1"),
            base_trans=by_name.get("K1翻译"),
            template_path=self._preview_template_path or None,
            translation_speed=self._preview_translation_speed,
            parent=self,
        )
        if not dlg.exec():
            return
        created = dlg.result_styles()
        if not created:
            return
        self._upsert_styles_into_library(created)
        no_trans_names = [v["Name"] for v in created if v["Name"].endswith("无翻译")]
        main_names = [
            v["Name"] for v in created
            if not v["Name"].endswith("翻译") and not v["Name"].endswith("无翻译")
        ]
        new_rule = {
            "mode": "dual" if len(main_names) >= 2 else "single",
            "styles": main_names,
            "trans_styles": [settings.derive_translation_style(s) for s in main_names],
            "no_trans_styles": no_trans_names if no_trans_names else main_names,
            "countdown": False,
        }
        existing_keys = {rec["name_edit"].text().strip() for rec in self._rule_rows} | {
            rec["rule_key"] for rec in self._rule_rows
        }
        idx = max(2, len(self._rule_rows) + 1)
        gname = f"歌词{idx}"
        while gname in existing_keys:
            idx += 1
            gname = f"歌词{idx}"
        rules = self._collect_bindings(validate=False) or copy.deepcopy(settings.DEFAULT_STYLE_GROUPS)
        ordered: dict[str, dict] = {k: v for k, v in rules.items() if k != "__default__"}
        ordered[gname] = new_rule
        self._populate_bindings_cards(ordered)

    @staticmethod
    def _rule_style_names(rule: dict | None) -> set[str]:
        names: set[str] = set()
        if not isinstance(rule, dict):
            return names
        for key in ("styles", "no_trans_styles", "trans_styles"):
            for s in rule.get(key) or []:
                clean = str(s or "").strip()
                if clean:
                    names.add(clean)
        for s in rule.get("styles") or []:
            tr = settings.derive_translation_style(str(s or "").strip())
            if tr:
                names.add(tr)
        return names

    def _remove_rule_row(self, rec: dict) -> None:
        if rec not in self._rule_rows:
            return
        self._rule_rows.remove(rec)
        w = rec["card"]
        self.groups_lay.removeWidget(w)
        w.setParent(None)
        w.deleteLater()

        doomed = self._rule_style_names(rec.get("rule"))
        if doomed:
            self._pending_removed_styles |= doomed

    def _reset_bindings(self) -> None:
        self._populate_bindings_cards(copy.deepcopy(settings.DEFAULT_STYLE_GROUPS))

    def _refresh_rule_combo_options(self) -> None:
        self._refresh_group_badges()

    # -------------------------------------------------------- ⑤-3: 模板参数
    def _build_params_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        card = Card("模板默认参数")
        desc = QLabel("这些默认值用于 ⑤「应用模板」双行交错、Intro 倒计时与歌手上色。")
        desc.setStyleSheet("color:#7E8594; font-size:12px;")
        card.v.addWidget(desc)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(12)

        self.spins: dict[str, MiuixSpinBox] = {}
        rows = [
            ("首句提前", "advance", 3000, 0, 15000),
            ("末句延后", "extend", 1000, 0, 15000),
            ("分段阈值", "sep", 4000, 0, 60000),
        ]
        for row_idx, (label_text, key, default_val, low, high) in enumerate(rows):
            lbl = QLabel(label_text)
            lbl.setObjectName("FieldLabel")
            spin = MiuixSpinBox()
            spin.setRange(low, high)
            spin.setSingleStep(100)
            spin.setValue(default_val)
            spin.setSuffix(" ms")
            spin.setFixedWidth(156)
            grid.addWidget(lbl, row_idx, 0)
            grid.addWidget(spin, row_idx, 1, Qt.AlignLeft)
            self.spins[key] = spin

        lbl_cd = QLabel("Intro 倒计时")
        lbl_cd.setObjectName("FieldLabel")
        cd_row = QHBoxLayout()
        cd_row.setSpacing(10)
        self.chk_countdown = MiuixCheckBox("允许生成 Intro 倒计时")
        self.countdown_edit = QLineEdit("●●●")
        self.countdown_edit.setFixedWidth(104)
        self.countdown_edit.setPlaceholderText("●●●")
        cd_row.addWidget(self.chk_countdown)
        cd_row.addWidget(self.countdown_edit)
        cd_row.addStretch(1)
        grid.addWidget(lbl_cd, 3, 0)
        grid.addLayout(cd_row, 3, 1)

        lbl_res = QLabel("无视频时的默认分辨率")
        lbl_res.setObjectName("FieldLabel")
        self.play_res = MiuixComboBox()
        self.play_res.addItems(["1920 × 1080", "2560 × 1440"])
        self.play_res.setFixedWidth(186)
        grid.addWidget(lbl_res, 4, 0)
        grid.addWidget(self.play_res, 4, 1, Qt.AlignLeft)

        lbl_singer = QLabel("歌手上色")
        lbl_singer.setObjectName("FieldLabel")
        self.chk_singer = MiuixCheckBox("模板展开后自动运行「演唱者卡上色.lua」")
        grid.addWidget(lbl_singer, 5, 0)
        grid.addWidget(self.chk_singer, 5, 1, Qt.AlignLeft)

        lbl_furi = QLabel("振假名垂直偏移")
        lbl_furi.setObjectName("FieldLabel")
        furi_row = QHBoxLayout()
        furi_row.setSpacing(10)
        self.spin_furigana_offset = MiuixSpinBox()
        self.spin_furigana_offset.setRange(-30, 40)
        self.spin_furigana_offset.setSingleStep(1)
        self.spin_furigana_offset.setValue(18)
        self.spin_furigana_offset.setSuffix(" px")
        self.spin_furigana_offset.setFixedWidth(136)
        furi_hint = QLabel("默认 18，越小越靠上 · 同步预渲染")
        furi_hint.setStyleSheet("color:#7E8594; font-size:12px;")
        furi_row.addWidget(self.spin_furigana_offset)
        furi_row.addWidget(furi_hint)
        furi_row.addStretch(1)
        grid.addWidget(lbl_furi, 6, 0)
        grid.addLayout(furi_row, 6, 1)

        grid.setColumnStretch(1, 1)
        card.v.addLayout(grid)

        btn_row = QHBoxLayout()
        self.btn_style_params = button("模板观感参数…", "Secondary")
        self.btn_style_params.setToolTip("可视化编辑 1c/2c/3c/4c、描边、模糊、投影、提亮系数等，并实时预览")
        self.btn_style_params.clicked.connect(self._edit_template_style)
        btn_row.addWidget(self.btn_style_params)
        self.btn_reset_params = button("恢复默认参数", "Ghost")
        self.btn_reset_params.clicked.connect(self._reset_params)
        btn_row.addWidget(self.btn_reset_params)
        btn_row.addStretch(1)
        card.v.addLayout(btn_row)
        card.v.addStretch(1)
        lay.addWidget(card, 1)
        return page

    def _reset_params(self) -> None:
        self._template_style_edit = template_params.default_params()
        self._apply_params_to_ui(copy.deepcopy(settings.DEFAULT_TEMPLATE_PARAMS))

    def _edit_template_style(self) -> None:
        from .template_style_dialog import TemplateStyleDialog
        initial = copy.deepcopy(
            getattr(self, "_template_style_edit", None)
            or template_params.default_params())
        initial["furigana_offset"] = int(self.spin_furigana_offset.value())
        dlg = TemplateStyleDialog(initial, self)
        if dlg.exec():
            self._template_style_edit = dlg.result_params()
            self.spin_furigana_offset.setValue(
                int(self._template_style_edit["furigana_offset"]))

    # -------------------------------------------------------- 歌手管理
    def _build_singers_page(self) -> QWidget:
        page = QWidget()
        root = QHBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        self._singer_records: list[dict] = []
        self._singer_filtered: list[int] = []
        self._singer_cur_idx: int = -1
        self._singer_cur_ass_color: str = "&H00FFFFFF&"

        left_card = Card("全局歌手库")
        self.singer_search = QLineEdit()
        self.singer_search.setPlaceholderText("搜索歌手 / 别名…")
        self.singer_search.setClearButtonEnabled(True)
        self.singer_search.textChanged.connect(self._refresh_singer_list)
        left_card.v.addWidget(self.singer_search)

        self.singer_list = QListWidget()
        self.singer_list.currentRowChanged.connect(self._on_singer_selected)
        left_card.v.addWidget(self.singer_list, 1)

        l_ops = QHBoxLayout()
        l_ops.setSpacing(8)
        self.btn_singer_new = button("+ 新建", "Secondary")
        self.btn_singer_del = button("删除", "Ghost")
        self.btn_singer_new.clicked.connect(self._new_singer)
        self.btn_singer_del.clicked.connect(self._delete_singer)
        l_ops.addWidget(self.btn_singer_new)
        l_ops.addWidget(self.btn_singer_del)
        l_ops.addStretch(1)
        left_card.v.addLayout(l_ops)
        root.addWidget(left_card, 4)

        right_col = QVBoxLayout()
        right_col.setSpacing(12)

        edit_card = Card("歌手编辑")
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(10)

        self.singer_name_edit = QLineEdit()
        self.singer_name_edit.setPlaceholderText("输入歌手标准名")
        self.singer_alias_edit = QLineEdit()
        self.singer_alias_edit.setPlaceholderText("多个别名用逗号分隔，用于自动匹配")
        self.singer_color_btn = QPushButton("选择代表色")
        self.singer_color_btn.setCursor(Qt.PointingHandCursor)
        self.singer_color_btn.setFixedHeight(32)
        self.singer_color_btn.clicked.connect(self._pick_singer_color)

        for row_i, (lbl, w) in enumerate((
                ("名字", self.singer_name_edit),
                ("别名", self.singer_alias_edit),
                ("代表色", self.singer_color_btn))):
            lb = QLabel(lbl)
            lb.setObjectName("FieldLabel")
            form.addWidget(lb, row_i, 0)
            form.addWidget(w, row_i, 1)
        form.setColumnStretch(1, 1)
        edit_card.v.addLayout(form)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.btn_singer_save = button("保存修改", "Primary")
        self.btn_singer_save.clicked.connect(self._save_current_singer)
        save_row.addWidget(self.btn_singer_save)
        edit_card.v.addLayout(save_row)
        right_col.addWidget(edit_card)

        batch_card = Card("批量导入 / 导出与维护")
        b_desc = QLabel("数据格式与 singers.json 一致；支持一键复制 AI 整理提示词批量导入。")
        b_desc.setWordWrap(True)
        b_desc.setStyleSheet("color:#7E8594; font-size:12px;")
        batch_card.v.addWidget(b_desc)

        b_grid = QGridLayout()
        b_grid.setHorizontalSpacing(8)
        b_grid.setVerticalSpacing(8)
        self.btn_singer_manual_import = button("手动导入歌手数据…", "Primary")
        self.btn_singer_import_json = button("导入 JSON 文件…", "Secondary")
        self.btn_singer_export_json = button("导出 JSON 备份…", "Secondary")
        self.btn_singer_sort = button("按名称排序", "Ghost")
        self.btn_singer_manual_import.clicked.connect(self._open_manual_singer_import)
        self.btn_singer_import_json.clicked.connect(self._import_singer_json)
        self.btn_singer_export_json.clicked.connect(self._export_singer_json)
        self.btn_singer_sort.clicked.connect(self._sort_singers)
        b_grid.addWidget(self.btn_singer_manual_import, 0, 0)
        b_grid.addWidget(self.btn_singer_import_json, 0, 1)
        b_grid.addWidget(self.btn_singer_export_json, 1, 0)
        b_grid.addWidget(self.btn_singer_sort, 1, 1)
        batch_card.v.addLayout(b_grid)
        self.lbl_singer_summary = QLabel("")
        self.lbl_singer_summary.setStyleSheet("color:#7E8594; font-size:12px;")
        batch_card.v.addWidget(self.lbl_singer_summary)
        batch_card.v.addStretch(1)
        right_col.addWidget(batch_card, 1)

        root.addLayout(right_col, 5)
        self._reload_singers()
        return page

    def _reload_singers(self) -> None:
        self._singer_records = singers.load()
        self._refresh_singer_list()

    def _refresh_singer_list(self) -> None:
        kw = self.singer_search.text().strip().lower() if hasattr(self, "singer_search") else ""
        self.singer_list.blockSignals(True)
        self.singer_list.clear()
        self._singer_filtered.clear()
        for idx, rec in enumerate(self._singer_records):
            name = str(rec.get("name") or "")
            aliases = list(rec.get("aliases") or [])
            hay = " ".join([name, *aliases]).lower()
            if kw and kw not in hay:
                continue
            self._singer_filtered.append(idx)
            suffix = f"  （{' / '.join(aliases[:3])}）" if aliases else ""
            item = QListWidgetItem(_singer_swatch_icon(rec.get("primary") or "&H00FFFFFF&"), f"{name}{suffix}")
            item.setSizeHint(QSize(0, 30))
            self.singer_list.addItem(item)
        self.singer_list.blockSignals(False)
        if hasattr(self, "lbl_singer_summary"):
            self.lbl_singer_summary.setText(f"当前全局歌手库共 {len(self._singer_records)} 位歌手")
        if self._singer_filtered:
            row = 0
            if self._singer_cur_idx in self._singer_filtered:
                row = self._singer_filtered.index(self._singer_cur_idx)
            self.singer_list.setCurrentRow(row)
            self._on_singer_selected(row)
        else:
            self._singer_cur_idx = -1

    def _sync_singer_color_btn(self) -> None:
        qc = colors.ass_to_qcolor(self._singer_cur_ass_color)
        hx = qc.name().upper()
        luma = qc.red() * 0.299 + qc.green() * 0.587 + qc.blue() * 0.114
        fg = "#1E2430" if luma > 165 else "#FFFFFF"
        self.singer_color_btn.setText(f"{hx}  ({self._singer_cur_ass_color})")
        self.singer_color_btn.setStyleSheet(
            f"QPushButton {{ background:{hx}; color:{fg}; border:1px solid #D5DBE6;"
            " border-radius:9px; padding:0 12px; font-weight:600; }")

    def _on_singer_selected(self, row: int) -> None:
        if not (0 <= row < len(self._singer_filtered)):
            self._singer_cur_idx = -1
            return
        idx = self._singer_filtered[row]
        self._singer_cur_idx = idx
        rec = self._singer_records[idx]
        self.singer_name_edit.setText(str(rec.get("name") or ""))
        self.singer_alias_edit.setText(", ".join(rec.get("aliases") or []))
        self._singer_cur_ass_color = str(rec.get("primary") or "&H00FFFFFF&")
        self._sync_singer_color_btn()

    def _pick_singer_color(self) -> None:
        dlg = ColorPickerDialog(colors.ass_to_qcolor(self._singer_cur_ass_color), self)
        if dlg.exec():
            self._singer_cur_ass_color = colors.qcolor_to_ass(dlg.color())
            self._sync_singer_color_btn()

    def _new_singer(self) -> None:
        self._singer_records.append({
            "name": f"新歌手 {len(self._singer_records) + 1}",
            "aliases": [],
            "primary": "&H00FFFFFF&",
            "secondary": "&H000000FF&",
            "outline": "&H00000000&",
            "shadow": "&H80000000&",
        })
        singers.save(self._singer_records)
        self._singer_cur_idx = len(self._singer_records) - 1
        self.singer_search.clear()
        self._refresh_singer_list()

    def _delete_singer(self) -> None:
        if not (0 <= self._singer_cur_idx < len(self._singer_records)):
            return
        name = self._singer_records[self._singer_cur_idx].get("name", "")
        if not dialogs.ask_confirm(self, "删除歌手", f"确定从全局歌手库删除「{name}」？", ok_text="删除", danger=True):
            return
        self._singer_records.pop(self._singer_cur_idx)
        singers.save(self._singer_records)
        self._singer_cur_idx = min(self._singer_cur_idx, len(self._singer_records) - 1)
        self._refresh_singer_list()

    def _save_current_singer(self) -> None:
        if not (0 <= self._singer_cur_idx < len(self._singer_records)):
            return
        name = self.singer_name_edit.text().strip()
        if not name:
            dialogs.show_warning(self, "歌手编辑", "歌手名字不能为空")
            return
        aliases = [a.strip() for a in self.singer_alias_edit.text().replace("，", ",").split(",") if a.strip()]
        rec = self._singer_records[self._singer_cur_idx]
        rec["name"] = name
        rec["aliases"] = aliases
        rec["primary"] = self._singer_cur_ass_color
        singers.save(self._singer_records)
        self._refresh_singer_list()

    def _open_manual_singer_import(self) -> None:
        dlg = _ManualSingerImportDialog(self)
        if dlg.exec():
            added, updated = dlg.stats
            self._reload_singers()
            dialogs.show_info(self, "手动导入歌手", f"导入完成：新增 {added} 位，更新 {updated} 位。")

    def _import_singer_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入歌手 JSON 文件", "", "JSON 文件 (*.json);;所有文件 (*.*)")
        if not path:
            return
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            dialogs.show_warning(self, "导入 JSON", f"读取失败：{exc}")
            return
        recs, warns = singers.parse_manual_import(raw)
        if not recs:
            dialogs.show_warning(self, "导入 JSON", warns[0] if warns else "未识别到有效歌手数据")
            return
        added, updated = singers.merge_records(recs, mode="merge")
        self._reload_singers()
        dialogs.show_info(self, "导入 JSON", f"导入完成：新增 {added} 位，更新 {updated} 位。")

    def _export_singer_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出歌手 JSON 备份", "singers.json", "JSON 文件 (*.json)")
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(singers.load(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            dialogs.show_info(self, "导出 JSON", f"已导出至：{path}")
        except OSError as exc:
            dialogs.show_warning(self, "导出 JSON", f"导出失败：{exc}")

    def _sort_singers(self) -> None:
        recs = sorted(singers.load(), key=lambda r: str(r.get("name") or "").lower())
        singers.save(recs)
        self._reload_singers()

    # -------------------------------------------------------- ⑥ 压制与导出
    def _build_render_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")

        container = QWidget()
        container.setObjectName("SettingsScrollBody")
        container.setStyleSheet("#SettingsScrollBody { background:transparent; }")
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        rc = Card("默认压制参数")
        rdesc = QLabel("新建或打开工程进入 ⑥「压制导出」时将默认采用以下视频编码设置。")
        rdesc.setStyleSheet("color:#7E8594; font-size:12px;")
        rc.v.addWidget(rdesc)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)

        self.cmb_def_encoder = MiuixComboBox()
        self.cmb_def_encoder.addItem("NVENC", "nvenc")
        self.cmb_def_encoder.addItem("AMD AMF", "amf")
        self.cmb_def_encoder.addItem("CPU", "cpu")
        self.cmb_def_encoder.setFixedWidth(176)

        self.cmb_def_codec = MiuixComboBox()
        self.cmb_def_codec.addItem("AV1", "av1")
        self.cmb_def_codec.addItem("H.265 (HEVC)", "hevc")
        self.cmb_def_codec.addItem("H.264", "h264")
        self.cmb_def_codec.setFixedWidth(140)

        self.cmb_def_depth = MiuixComboBox()
        self.cmb_def_depth.addItem("8 bit", 8)
        self.cmb_def_depth.addItem("10 bit", 10)
        self.cmb_def_depth.setFixedWidth(140)

        self.cmb_def_preset = MiuixComboBox()
        self.cmb_def_preset.addItem("质量优先", "quality")
        self.cmb_def_preset.addItem("均衡", "default")
        self.cmb_def_preset.addItem("速度优先", "performance")
        self.cmb_def_preset.setFixedWidth(160)

        self.cmb_def_rate_mode = MiuixComboBox()
        self.cmb_def_rate_mode.addItem("VBR", "vbr")
        self.cmb_def_rate_mode.addItem("CBR", "cbr")
        self.cmb_def_rate_mode.setFixedWidth(140)

        self.spin_def_bitrate = MiuixSpinBox()
        self.spin_def_bitrate.setRange(100, 60000)
        self.spin_def_bitrate.setSingleStep(100)
        self.spin_def_bitrate.setSuffix(" kbps")
        self.spin_def_bitrate.setFixedWidth(160)

        self.spin_def_vbr_quality = MiuixSpinBox()
        self.spin_def_vbr_quality.setRange(0, 51)
        self.spin_def_vbr_quality.setSpecialValueText("自动")
        self.spin_def_vbr_quality.setFixedWidth(140)

        self.chk_def_cover = MiuixCheckBox("默认同时导出封面")
        self.chk_def_keep_audio = MiuixCheckBox("默认保留此音轨")

        pairs = [
            ("默认编码器", self.cmb_def_encoder, "默认输出编码", self.cmb_def_codec),
            ("默认位深", self.cmb_def_depth, "默认质量预设", self.cmb_def_preset),
            ("默认编码模式", self.cmb_def_rate_mode, "默认码率", self.spin_def_bitrate),
        ]
        for row_idx, (l1, w1, l2, w2) in enumerate(pairs):
            lb1 = QLabel(l1); lb1.setObjectName("FieldLabel")
            lb2 = QLabel(l2); lb2.setObjectName("FieldLabel")
            grid.addWidget(lb1, row_idx, 0)
            grid.addWidget(w1, row_idx, 1, Qt.AlignLeft)
            grid.addWidget(lb2, row_idx, 2)
            grid.addWidget(w2, row_idx, 3, Qt.AlignLeft)

        lb_q = QLabel("VBR / CRF 质量")
        lb_q.setObjectName("FieldLabel")
        grid.addWidget(lb_q, 3, 0)
        grid.addWidget(self.spin_def_vbr_quality, 3, 1, Qt.AlignLeft)

        chk_row = QHBoxLayout()
        chk_row.setContentsMargins(0, 2, 0, 0)
        chk_row.setSpacing(20)
        chk_row.addWidget(self.chk_def_cover)
        chk_row.addWidget(self.chk_def_keep_audio)
        chk_row.addStretch(1)
        grid.addLayout(chk_row, 4, 0, 1, 4)
        grid.setColumnStretch(3, 1)
        rc.v.addLayout(grid)
        self.cmb_def_encoder.currentIndexChanged.connect(self._sync_def_encoder_codecs)
        self.cmb_def_codec.currentIndexChanged.connect(self._sync_def_render_controls)
        lay.addWidget(rc)

        tc = Card("压制导出「标签快捷选入」管理")
        tdesc = QLabel("管理 ⑥ 页面视频名称旁的可选标签；勾选的标签将作为新建工程的默认前缀。")
        tdesc.setStyleSheet("color:#7E8594; font-size:12px;")
        tc.v.addWidget(tdesc)

        self.lbl_tag_preview = QLabel("新建工程默认前缀：")
        self.lbl_tag_preview.setStyleSheet("color:#2A5DE6; font-size:12px; font-weight:600;")
        tc.v.addWidget(self.lbl_tag_preview)

        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.tag_input = QLineEdit()
        self.tag_input.setPlaceholderText("输入新标签名称，如：4K / 无损 / 原版")
        self.btn_tag_add = button("+ 添加标签", "Secondary")
        self.btn_tag_add.clicked.connect(self._add_export_tag)
        self.tag_input.returnPressed.connect(self._add_export_tag)
        add_row.addWidget(self.tag_input, 1)
        add_row.addWidget(self.btn_tag_add)
        tc.v.addLayout(add_row)

        self._tag_records: list[dict] = []
        self._active_tag_idx: int = -1
        self.tag_flow_box = QFrame()
        self.tag_flow_box.setObjectName("TagFlowBox")
        self.tag_flow_box.setStyleSheet(
            "QFrame#TagFlowBox { background:#F8F9FC; border:1px solid #EAEDF3; border-radius:12px; }")
        self.tag_flow_box.setMinimumHeight(96)
        self.tag_flow_lay = _FlowLayout(self.tag_flow_box, margin=12, hspacing=8, vspacing=8)
        tc.v.addWidget(self.tag_flow_box)

        tag_btns = QHBoxLayout()
        tag_btns.setSpacing(8)
        self.btn_tag_rename = button("重命名", "Secondary")
        self.btn_tag_up = button("左移", "Secondary")
        self.btn_tag_down = button("右移", "Secondary")
        self.btn_tag_del = button("删除", "Ghost")
        self.btn_tag_reset = button("恢复默认", "Ghost")
        self.btn_tag_rename.clicked.connect(self._rename_export_tag)
        self.btn_tag_up.clicked.connect(lambda: self._move_export_tag(-1))
        self.btn_tag_down.clicked.connect(lambda: self._move_export_tag(1))
        self.btn_tag_del.clicked.connect(self._delete_export_tag)
        self.btn_tag_reset.clicked.connect(self._reset_export_tags)
        for btn in (self.btn_tag_rename, self.btn_tag_up, self.btn_tag_down,
                    self.btn_tag_del):
            tag_btns.addWidget(btn)
        tag_btns.addStretch(1)
        tag_btns.addWidget(self.btn_tag_reset)
        tc.v.addLayout(tag_btns)
        lay.addWidget(tc, 1)

        scroll.setWidget(container)
        return scroll

    def _sync_def_encoder_codecs(self) -> None:
        enc = str(self.cmb_def_encoder.currentData() or "nvenc").lower()
        sup = render_core.supported_codecs_for_encoder(enc)
        model = self.cmb_def_codec.model()
        if isinstance(model, QStandardItemModel):
            for idx in range(self.cmb_def_codec.count()):
                c = str(self.cmb_def_codec.itemData(idx) or "").lower()
                item = model.item(idx)
                if item is not None:
                    item.setEnabled(bool(sup.get(c, True)))
        cur = str(self.cmb_def_codec.currentData() or "av1").lower()
        if not sup.get(cur, False):
            best = render_core.preferred_codec_for_encoder(enc, cur)
            self._set_combo_data(self.cmb_def_codec, best)
        self._sync_def_render_controls()

    def _sync_def_render_controls(self) -> None:
        codec = self.cmb_def_codec.currentData()
        self.cmb_def_depth.setEnabled(codec in ("hevc", "av1"))
        if codec == "h264" and self.cmb_def_depth.currentData() == 10:
            self.cmb_def_depth.setCurrentIndex(0)

    def _apply_tag_pill_style(self, btn: QPushButton, checked: bool, active: bool) -> None:
        if checked:
            border = "2px solid #1649B8" if active else "1px solid #2A6BDB"
            btn.setStyleSheet(
                f"QPushButton {{ background:#2A6BDB; color:#FFFFFF; border:{border};"
                " border-radius:14px; padding:5px 14px; font-size:12px; font-weight:600; }"
                "QPushButton:hover { background:#235DC4; }")
        else:
            border = "2px solid #2A6BDB" if active else "1px solid #E2E6EE"
            btn.setStyleSheet(
                f"QPushButton {{ background:#FFFFFF; color:#3A4250; border:{border};"
                " border-radius:14px; padding:5px 14px; font-size:12px; }"
                "QPushButton:hover { background:#F0F4FB; border-color:#B8C9EC; }")

    def _on_tag_pill_clicked(self, idx: int) -> None:
        if not (0 <= idx < len(self._tag_records)):
            return
        rec = self._tag_records[idx]
        rec["checked"] = not rec["checked"]
        self._active_tag_idx = idx
        self._refresh_tag_pills()
        self._update_tag_preview()

    def _refresh_tag_pills(self) -> None:
        for i, rec in enumerate(self._tag_records):
            btn = rec["btn"]
            checked = bool(rec["checked"])
            btn.setText(f"✓ {rec['name']}" if checked else rec["name"])
            self._apply_tag_pill_style(btn, checked, i == self._active_tag_idx)

    def _populate_export_tags(self, tags: list[str], defaults: list[str]) -> None:
        default_set = set(defaults)
        while self.tag_flow_lay.count():
            item = self.tag_flow_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._tag_records.clear()
        for tag in tags:
            clean = str(tag or "").strip()
            if not clean:
                continue
            btn = QPushButton(clean)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            btn.setFixedHeight(28)
            rec_idx = len(self._tag_records)
            btn.clicked.connect(lambda _=False, i=rec_idx: self._on_tag_pill_clicked(i))
            self.tag_flow_lay.addWidget(btn)
            self._tag_records.append({
                "name": clean,
                "checked": clean in default_set,
                "btn": btn,
            })
        if self._tag_records and not (0 <= self._active_tag_idx < len(self._tag_records)):
            self._active_tag_idx = 0
        elif not self._tag_records:
            self._active_tag_idx = -1
        self._refresh_tag_pills()
        self._update_tag_preview()

    def _collect_export_tags(self) -> tuple[list[str], list[str]]:
        tags: list[str] = []
        defaults: list[str] = []
        for rec in self._tag_records:
            name = str(rec["name"]).strip()
            if not name or name in tags:
                continue
            tags.append(name)
            if rec["checked"]:
                defaults.append(name)
        return tags or list(settings.DEFAULT_EXPORT_TAGS), defaults

    def _update_tag_preview(self) -> None:
        _, defaults = self._collect_export_tags()
        prefix = f"【{'/'.join(defaults)}】" if defaults else "未设置"
        self.lbl_tag_preview.setText(f"新建工程默认前缀：{prefix}")

    def _add_export_tag(self) -> None:
        name = settings._clean_tag(self.tag_input.text())
        if not name:
            return
        tags, defaults = self._collect_export_tags()
        if name in tags:
            dialogs.show_warning(self, "添加标签", f"标签「{name}」已存在")
            return
        tags.append(name)
        self._active_tag_idx = len(tags) - 1
        self._populate_export_tags(tags, defaults)
        self.tag_input.clear()

    def _rename_export_tag(self) -> None:
        row = self._active_tag_idx
        if not (0 <= row < len(self._tag_records)):
            return
        old = self._tag_records[row]["name"]
        text, ok = dialogs.ask_text(
            self, "重命名标签", "输入新的标签名称：", initial=old,
        )
        if not ok:
            return
        new_name = settings._clean_tag(text)
        if not new_name:
            dialogs.show_warning(self, "重命名标签", "标签名称不能为空")
            return
        if new_name != old and any(r["name"] == new_name for r in self._tag_records):
            dialogs.show_warning(self, "重命名标签", f"标签「{new_name}」已存在")
            return
        self._tag_records[row]["name"] = new_name
        self._refresh_tag_pills()
        self._update_tag_preview()

    def _move_export_tag(self, delta: int) -> None:
        row = self._active_tag_idx
        nxt = row + delta
        if not (0 <= row < len(self._tag_records)) or not (0 <= nxt < len(self._tag_records)):
            return
        tags, defaults = self._collect_export_tags()
        tags[row], tags[nxt] = tags[nxt], tags[row]
        self._active_tag_idx = nxt
        self._populate_export_tags(tags, defaults)

    def _delete_export_tag(self) -> None:
        row = self._active_tag_idx
        if not (0 <= row < len(self._tag_records)):
            return
        if len(self._tag_records) <= 1:
            dialogs.show_warning(self, "删除标签", "至少保留一个标签")
            return
        name = self._tag_records[row]["name"]
        if not dialogs.ask_confirm(
                self, "删除标签", f"确定从快捷标签列表中删除「{name}」？",
                ok_text="删除", danger=True):
            return
        tags, defaults = self._collect_export_tags()
        tags.pop(row)
        defaults = [d for d in defaults if d != name]
        self._active_tag_idx = min(row, len(tags) - 1)
        self._populate_export_tags(tags, defaults)

    def _reset_export_tags(self) -> None:
        self._active_tag_idx = 0
        self._populate_export_tags(
            list(settings.DEFAULT_EXPORT_TAGS),
            list(settings.DEFAULT_ACTIVE_EXPORT_TAGS),
        )

    # -------------------------------------------------------- ① 歌词搜索
    def _build_lyric_search_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background:transparent; border:none; }")

        container = QWidget()
        container.setObjectName("SettingsScrollBody")
        container.setStyleSheet("#SettingsScrollBody { background:transparent; }")
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        sc = Card("搜索平台与聚合设置")
        s_grid = QGridLayout()
        s_grid.setHorizontalSpacing(12)
        s_grid.setVerticalSpacing(10)

        lb_src = QLabel("启用平台")
        lb_src.setObjectName("FieldLabel")
        s_grid.addWidget(lb_src, 0, 0)
        src_row = QHBoxLayout()
        src_row.setSpacing(14)
        self.chk_ls_sources: dict[str, MiuixCheckBox] = {}
        for code, label in lyric_search.SOURCES:
            chk = MiuixCheckBox(label)
            self.chk_ls_sources[code] = chk
            src_row.addWidget(chk)
        src_row.addStretch(1)
        s_grid.addLayout(src_row, 0, 1, 1, 3)

        self.cmb_ls_default_src = MiuixComboBox()
        self.cmb_ls_default_src.addItem("全部聚合", "all")
        for code, label in lyric_search.SOURCES:
            self.cmb_ls_default_src.addItem(label, code)
        self.cmb_ls_default_src.setMinimumWidth(160)
        lb_def = QLabel("默认搜索源")
        lb_def.setObjectName("FieldLabel")
        s_grid.addWidget(lb_def, 1, 0)
        s_grid.addWidget(self.cmb_ls_default_src, 1, 1, Qt.AlignLeft)

        self.spin_ls_limit = MiuixSpinBox()
        self.spin_ls_limit.setRange(5, 30)
        self.spin_ls_limit.setSuffix(" 条/源")
        self.spin_ls_limit.setFixedWidth(120)
        lb_lim = QLabel("每源上限")
        lb_lim.setObjectName("FieldLabel")
        s_grid.addWidget(lb_lim, 1, 2)
        s_grid.addWidget(self.spin_ls_limit, 1, 3, Qt.AlignLeft)
        s_grid.setColumnStretch(3, 1)
        sc.v.addLayout(s_grid)
        lay.addWidget(sc)

        ic = Card("导入与清洗选项")
        self.chk_ls_prefer_verbatim = MiuixCheckBox("优先获取逐字歌词并自动生成 ④ 逐音时轴")
        self.chk_ls_keep_ts = MiuixCheckBox("保留 LRC 行级时间戳")
        self.chk_ls_filter_credits = MiuixCheckBox("自动过滤作词 / 作曲 / 编曲等制作人员行")
        self.chk_ls_auto_bilingual = MiuixCheckBox("含翻译时自动切双语并合成")
        self.chk_ls_to_simp = MiuixCheckBox("繁体翻译自动转简体")
        for chk in (self.chk_ls_prefer_verbatim, self.chk_ls_keep_ts,
                    self.chk_ls_filter_credits, self.chk_ls_auto_bilingual,
                    self.chk_ls_to_simp):
            ic.v.addWidget(chk)
        lay.addWidget(ic)
        lay.addStretch(1)

        scroll.setWidget(container)
        return scroll

    def _browse_lddc_dir(self) -> None:
        picked = QFileDialog.getExistingDirectory(
            self, "选择 LDDC 仓库或源码根目录", self.edit_lddc_dir.text().strip() or "",
        )
        if picked:
            self.edit_lddc_dir.setText(picked)

    def _refresh_lddc_status(self) -> None:
        info = lyric_search.lddc_status(self.edit_lddc_dir.text().strip())
        if info["available"]:
            self.lbl_lddc_status.setStyleSheet("color:#128A5B; font-size:12px;")
            self.lbl_lddc_status.setText(f"● LDDC 已就绪：{info['path']}")
        else:
            self.lbl_lddc_status.setStyleSheet("color:#7E8594; font-size:12px;")
            self.lbl_lddc_status.setText("○ 未检测到 LDDC，使用内置多源")

    # -------------------------------------------------------- ⑤-2: 功能性样式
    def _build_functional_styles_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        card = Card("功能性样式：名称锁定且禁止删除")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        host.setStyleSheet("background:transparent;")
        self.func_lay = QVBoxLayout(host)
        self.func_lay.setContentsMargins(0, 2, 4, 2)
        self.func_lay.setSpacing(10)
        self.func_lay.addStretch(1)
        scroll.setWidget(host)
        card.v.addWidget(scroll, 1)
        lay.addWidget(card, 1)
        return page

    def _refresh_functional_styles_page(self) -> None:
        if not hasattr(self, "func_lay"):
            return
        while self.func_lay.count() > 1:
            item = self.func_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        by_name = {str(s.get("Name") or "").strip(): s for s in self.library if str(s.get("Name") or "").strip()}
        for grp_name, names in style_lib.FUNCTIONAL_STYLE_GROUPS:
            box = QFrame()
            box.setObjectName("FuncSubCard")
            box.setStyleSheet(
                "QFrame#FuncSubCard { background:#F6F7FA; border:1px solid #ECEEF3;"
                " border-radius:14px; }")
            vl = QVBoxLayout(box)
            vl.setContentsMargins(14, 10, 14, 10)
            vl.setSpacing(6)
            hdr = QLabel(grp_name)
            hdr.setStyleSheet("color:#1E2430; font-size:13px; font-weight:700;")
            vl.addWidget(hdr)
            for sname in names:
                entry = by_name.get(sname)
                row = QHBoxLayout()
                row.setSpacing(10)
                lbl_name = QLabel(sname)
                lbl_name.setFixedWidth(92)
                lbl_name.setStyleSheet("color:#2A313D; font-size:12.5px; font-weight:600;")
                row.addWidget(lbl_name)
                if entry:
                    info = QLabel(
                        f"{entry.get('Fontname', '')} · {entry.get('Fontsize', '')}pt · "
                        f"位置 {entry.get('Alignment', '2')} · "
                        f"L{entry.get('MarginL', '0')}/R{entry.get('MarginR', '0')}/V{entry.get('MarginV', '0')}"
                    )
                    info.setStyleSheet("color:#667085; font-size:12px;")
                else:
                    info = QLabel("未定义，点击恢复默认")
                    info.setStyleSheet("color:#B4761B; font-size:12px;")
                row.addWidget(info, 1)
                btn_edit = button("编辑", "Secondary")
                btn_edit.setFixedHeight(26)
                btn_edit.clicked.connect(lambda _=False, n=sname: self._edit_functional_style(n))
                btn_rst = button("恢复默认", "Ghost")
                btn_rst.setFixedHeight(26)
                btn_rst.clicked.connect(lambda _=False, n=sname: self._restore_functional_style_by_name(n))
                row.addWidget(btn_edit)
                row.addWidget(btn_rst)
                vl.addLayout(row)
            self.func_lay.insertWidget(max(0, self.func_lay.count() - 1), box)

    def _sync_functional_style_to_project(self, name: str, cleaned: dict) -> None:
        parent = self.parent()
        proj = getattr(parent, "project", None) if parent is not None else None
        if not isinstance(proj, dict):
            return
        try:
            from core import template as tpl_mod  # noqa: PLC0415
            existing = tpl_mod.project_styles(proj)
            if not existing:
                return
            updated = False
            for st in existing:
                if st.name == name:
                    st.values = dict(cleaned)
                    updated = True
                    break
            if not updated:
                existing.append(assfile.Style(dict(cleaned)))
            tpl_mod.store_project_styles(proj, existing)
        except Exception:  # noqa: BLE001
            pass

    def _edit_functional_style(self, name: str) -> None:
        from .style_editor import StyleEditorDialog  # noqa: PLC0415

        idx = next((i for i, s in enumerate(self.library) if str(s.get("Name") or "").strip() == name), -1)
        if idx < 0:
            defaults = style_lib.builtin_style_map()
            src = defaults.get(name) or _default_style(name)
            self.library.append({k: str(src.get(k, "0")) for k in assfile.STYLE_FIELDS})
            idx = len(self.library) - 1
        values = dict(self.library[idx])

        def apply(new_vals: dict) -> bool:
            cleaned = {k: str(new_vals.get(k, "0")) for k in assfile.STYLE_FIELDS}
            cleaned["Name"] = name
            self.library[idx] = cleaned
            self._save_library()
            self._sync_functional_style_to_project(name, cleaned)
            self._refresh_functional_styles_page()
            return True

        StyleEditorDialog(values, self, apply, scope=f"功能性样式 · {name}").exec()

    def _restore_functional_style_by_name(self, name: str) -> None:
        defaults = style_lib.builtin_style_map()
        src = defaults.get(name)
        if not src:
            return
        cleaned = {k: str(src.get(k, "0")) for k in assfile.STYLE_FIELDS}
        cleaned["Name"] = name
        idx = next((i for i, s in enumerate(self.library) if str(s.get("Name") or "").strip() == name), -1)
        if idx >= 0:
            self.library[idx] = cleaned
        else:
            self.library.append(cleaned)
        self._save_library()
        self._sync_functional_style_to_project(name, cleaned)
        self._refresh_functional_styles_page()

    def _reload_libraries(self, select: str | None = None) -> None:
        names = style_lib.list_libraries()
        self.lib_combo.blockSignals(True)
        self.lib_combo.clear()
        self.lib_combo.addItems(names)
        chosen = (select if select in names
                  else (self.library_name if self.library_name in names else names[0]))
        self.lib_combo.setCurrentText(chosen)
        self.lib_combo.blockSignals(False)
        self._load_library(chosen)

    def _on_library_changed(self, name: str) -> None:
        if name:
            self._load_library(name)

    def _load_library(self, name: str) -> None:
        self.library_name = name
        self.library = style_lib.load_library(name)
        self._refresh_group_badges()
        self._refresh_functional_styles_page()

    def _save_library(self) -> None:
        if self.library_name:
            style_lib.save_library(self.library_name, self.library)
            self.styles_changed = True
            self._refresh_group_badges()
            self._refresh_functional_styles_page()

    def _new_library(self) -> None:
        name, ok = dialogs.ask_text(
            self, "新建样式库", "输入新的全局样式库名称", placeholder="例如：默认双语库")
        if not ok or not name.strip():
            return
        created = style_lib.create_library(name.strip(), [])
        self.library_name = created
        self._reload_libraries(created)

    def _delete_library(self) -> None:
        if not self.library_name:
            return
        if not dialogs.ask_confirm(
                self, "删除样式库", f"确定删除样式库「{self.library_name}」？",
                ok_text="删除", danger=True):
            return
        style_lib.delete_library(self.library_name)
        self.library_name = ""
        self._reload_libraries()

    # -------------------------------------------------------- 存储管理
    def _build_storage_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        summary_card = Card("存储空间概览")
        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)

        def _metric_box(label: str, color: str = "#1E2430") -> QLabel:
            box = QFrame()
            box.setStyleSheet(
                "QFrame { background:#F7F8FA; border:1px solid #ECEEF3; border-radius:12px; }"
            )
            bl = QVBoxLayout(box)
            bl.setContentsMargins(12, 10, 12, 10)
            bl.setSpacing(2)
            t = QLabel(label)
            t.setStyleSheet("color:#7E8594; font-size:11.5px; border:none; background:transparent;")
            v = QLabel("—")
            v.setStyleSheet(f"color:{color}; font-size:16px; font-weight:700; border:none; background:transparent;")
            bl.addWidget(t)
            bl.addWidget(v)
            stats_row.addWidget(box, 1)
            return v

        self.lbl_st_total = _metric_box("总占用")
        self.lbl_st_core = _metric_box("核心工程文件")
        self.lbl_st_export = _metric_box("导出成品文件")
        self.lbl_st_cleanable = _metric_box("可清理缓存", "#1D5FD1")
        summary_card.v.addLayout(stats_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.chk_auto_clean_render = MiuixCheckBox("压制导出完成后自动清理该工程可重建缓存")
        action_row.addWidget(self.chk_auto_clean_render, 1)
        self.btn_st_refresh = button("刷新", "Secondary")
        self.btn_st_refresh.clicked.connect(self._refresh_storage_page)
        self.btn_st_clean_all = button("一键清理全部工程缓存", "Primary")
        self.btn_st_clean_all.clicked.connect(self._clean_all_project_caches)
        action_row.addWidget(self.btn_st_refresh)
        action_row.addWidget(self.btn_st_clean_all)
        summary_card.v.addLayout(action_row)
        lay.addWidget(summary_card)

        list_card = Card("工程占用明细")
        self.storage_table = QTableWidget(0, 5)
        self.storage_table.setHorizontalHeaderLabels(["工程名称", "总大小", "可清理缓存", "导出成品", "操作"])
        self.storage_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.storage_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.storage_table.verticalHeader().setVisible(False)
        self.storage_table.setAlternatingRowColors(False)
        self.storage_table.setShowGrid(False)
        hdr = self.storage_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.Fixed)
        self.storage_table.setColumnWidth(4, 156)
        list_card.v.addWidget(self.storage_table, 1)

        tip = QLabel("清理仅移除对齐临时副本、预览代理、波形 PCM 与模板中间文件，不会删除原视频、人声/伴奏、字幕或已导出的成品。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#8A8F99; font-size:11.5px;")
        list_card.v.addWidget(tip)
        lay.addWidget(list_card, 1)
        return page

    def _apply_storage_to_ui(self, data: dict) -> None:
        if hasattr(self, "chk_auto_clean_render"):
            st_cfg = settings.load_storage(data)
            self.chk_auto_clean_render.setChecked(bool(st_cfg.get("auto_clean_after_render", True)))

    def _collect_storage(self) -> dict:
        return {
            "auto_clean_after_render": bool(
                self.chk_auto_clean_render.isChecked()
                if hasattr(self, "chk_auto_clean_render")
                else True
            ),
        }

    def _refresh_storage_page(self) -> None:
        if not hasattr(self, "storage_table"):
            return
        rows = []
        total_all = core_all = export_all = clean_all = 0
        for item in projects.list_projects():
            st = projects.storage_stats(item["id"])
            total_all += int(st["total_bytes"])
            core_all += int(st["core_bytes"])
            export_all += int(st["export_bytes"])
            clean_all += int(st["cleanable_bytes"])
            rows.append((item, st))
        rows.sort(key=lambda pair: int(pair[1]["total_bytes"]), reverse=True)

        self.lbl_st_total.setText(projects.format_bytes(total_all))
        self.lbl_st_core.setText(projects.format_bytes(core_all))
        self.lbl_st_export.setText(projects.format_bytes(export_all))
        self.lbl_st_cleanable.setText(projects.format_bytes(clean_all))
        self.btn_st_clean_all.setEnabled(clean_all > 0)

        self.storage_table.setRowCount(len(rows))
        for r, (item, st) in enumerate(rows):
            self.storage_table.setRowHeight(r, 38)
            title = str(item.get("title") or item.get("id") or "未命名")
            name_item = QTableWidgetItem(title)
            name_item.setToolTip(str(item.get("dir") or ""))
            self.storage_table.setItem(r, 0, name_item)

            for c, key in ((1, "total_bytes"), (2, "cleanable_bytes"), (3, "export_bytes")):
                val_item = QTableWidgetItem(projects.format_bytes(int(st[key])))
                val_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if key == "cleanable_bytes" and int(st[key]) > 0:
                    val_item.setForeground(QColor("#1D5FD1"))
                self.storage_table.setItem(r, c, val_item)

            btn_wrap = QWidget()
            bl = QHBoxLayout(btn_wrap)
            bl.setContentsMargins(6, 4, 6, 4)
            bl.setSpacing(6)
            bl.setAlignment(Qt.AlignCenter)
            pid = str(item["id"])
            btn_clean = button("清缓存", "Secondary")
            btn_clean.setFixedHeight(26)
            btn_clean.setEnabled(int(st["cleanable_bytes"]) > 0)
            btn_clean.clicked.connect(lambda _=False, p=pid, t=title: self._clean_single_project_cache(p, t))
            export_n = len(st.get("export_paths") or [])
            export_b = int(st["export_bytes"])
            btn_exp = button("清成品", "Secondary")
            btn_exp.setFixedHeight(26)
            btn_exp.setEnabled(export_n > 0)
            btn_exp.clicked.connect(
                lambda _=False, p=pid, t=title, n=export_n, sz=export_b: self._clean_single_project_exports(p, t, n, sz)
            )
            bl.addWidget(btn_clean)
            bl.addWidget(btn_exp)
            self.storage_table.setCellWidget(r, 4, btn_wrap)

    def _clean_single_project_exports(self, pid: str, title: str, count: int, size: int) -> None:
        if not dialogs.ask_confirm(
                self,
                "清理导出成品",
                f"确定删除「{title}」已导出的 {count} 个成品文件（共 {projects.format_bytes(size)}）？\n核心工程文件与字幕均会保留。",
                ok_text="确认删除",
                danger=True,
        ):
            return
        res = projects.cleanup_exports(pid)
        freed = int(res.get("freed_bytes") or 0)
        self._refresh_storage_page()
        if freed > 0:
            dialogs.show_info(
                self, "清理完成",
                f"「{title}」已删除 {res.get('removed_files', 0)} 个成品文件，释放 {projects.format_bytes(freed)}。",
            )
        elif res.get("failed"):
            dialogs.show_warning(self, "清理提示", "部分成品文件正在使用中，未能全部删除。")

    def _clean_single_project_cache(self, pid: str, title: str) -> None:
        res = projects.cleanup_cache(pid)
        freed = int(res.get("freed_bytes") or 0)
        self._refresh_storage_page()
        if freed > 0:
            dialogs.show_info(
                self, "清理完成",
                f"「{title}」已释放 {projects.format_bytes(freed)} 缓存空间。",
            )
        elif res.get("failed"):
            dialogs.show_warning(self, "清理提示", "部分缓存文件正在使用中，未能全部清理。")

    def _clean_all_project_caches(self) -> None:
        if not dialogs.ask_confirm(
                self,
                "一键清理全部工程缓存",
                "将移除所有工程的对齐临时副本、预览代理、波形 PCM 与模板中间文件。\n核心工程文件、字幕与导出成品均会保留，确认继续？",
                ok_text="立即清理",
        ):
            return
        res = projects.cleanup_all_caches()
        freed = int(res.get("freed_bytes") or 0)
        self._refresh_storage_page()
        dialogs.show_info(
            self,
            "批量清理完成",
            f"已扫描 {res.get('projects', 0)} 个工程，共释放 {projects.format_bytes(freed)} 空间。",
        )

    # -------------------------------------------------------- 读写与保存
    def _apply_general_to_ui(self, data: dict) -> None:
        self.chk_auto_sep.setChecked(bool(data.get("auto_separate_on_open", True)))
        self.chk_auto_singer.setChecked(bool(data.get("auto_match_singer", True)))
        self._set_combo_data(
            self.cmb_reading_mode,
            str(data.get("reading_mode") or "local").strip().lower(),
        )
        self._set_combo_data(
            self.cmb_align_engine,
            str(data.get("align_engine") or "milikara").strip().lower(),
        )
        self._populate_gpu_combo(settings.load_gpu_device(data), force=False)
        render_defs = settings.load_render_defaults(data)
        self._set_combo_data(self.cmb_decode, render_defs.get("decode", "hw"))

    def _apply_render_to_ui(self, data: dict) -> None:
        rdef = settings.load_render_defaults(data)
        self._set_combo_data(self.cmb_def_encoder, rdef.get("encoder", "nvenc"))
        self._set_combo_data(self.cmb_def_codec, rdef.get("codec", "av1"))
        self._sync_def_encoder_codecs()
        self._set_combo_data(self.cmb_def_depth, int(rdef.get("depth", 8)))
        self._set_combo_data(self.cmb_def_preset, rdef.get("preset", "quality"))
        self._set_combo_data(self.cmb_def_rate_mode, rdef.get("rate_mode", "cbr"))
        self.spin_def_bitrate.setValue(int(rdef.get("bitrate", 5500)))
        self.spin_def_vbr_quality.setValue(int(rdef.get("vbr_quality", 0)))
        self.chk_def_cover.setChecked(bool(rdef.get("export_cover", True)))
        self.chk_def_keep_audio.setChecked(bool(rdef.get("keep_audio", False)))
        self._populate_export_tags(
            settings.load_export_tags(data),
            settings.load_default_export_tags(data),
        )

    def _apply_params_to_ui(self, params: dict) -> None:
        for key in ("advance", "extend", "sep"):
            self.spins[key].setValue(int(params.get(key, 0)))
        self.chk_countdown.setChecked(bool(params.get("countdown", True)))
        self.countdown_edit.setText(str(params.get("countdown_text") or "●●●"))
        res = params.get("play_res") or [1920, 1080]
        self.play_res.setCurrentIndex(0 if int(res[0]) <= 1920 else 1)
        self.chk_singer.setChecked(bool(params.get("singer_color", True)))
        if hasattr(self, "spin_furigana_offset"):
            self.spin_furigana_offset.setValue(
                max(-30, min(40, int(params.get("furigana_offset", 18)))))
        self._template_style_edit = template_params.normalize_params(
            params.get("template_style"))
        self._template_style_edit["furigana_offset"] = max(
            -30, min(40, int(params.get("furigana_offset", 18))))

    def _apply_lyric_search_to_ui(self, data: dict) -> None:
        ls = settings.load_lyric_search(data)
        enabled = set(ls.get("sources") or [s[0] for s in lyric_search.SOURCES])
        for code, chk in self.chk_ls_sources.items():
            chk.setChecked(code in enabled)
        self._set_combo_data(self.cmb_ls_default_src, ls.get("default_source", "all"))
        self.spin_ls_limit.setValue(int(ls.get("limit", 10)))
        self.chk_ls_prefer_verbatim.setChecked(bool(ls.get("prefer_verbatim", True)))
        self.chk_ls_keep_ts.setChecked(bool(ls.get("keep_timestamps", True)))
        self.chk_ls_filter_credits.setChecked(bool(ls.get("filter_credits", True)))
        self.chk_ls_auto_bilingual.setChecked(bool(ls.get("auto_bilingual", True)))
        self.chk_ls_to_simp.setChecked(bool(ls.get("trans_to_simplified", False)))

    def _load_from_settings(self) -> None:
        data = settings.load()
        self._apply_general_to_ui(data)
        self._populate_bindings_cards(settings.load_style_groups(data))
        self._apply_params_to_ui(settings.load_template_defaults(data))
        self._apply_render_to_ui(data)
        self._apply_lyric_search_to_ui(data)
        self._apply_storage_to_ui(data)
        self._refresh_storage_page()

    @staticmethod
    def _trans_value(combo: MiuixComboBox) -> str:
        text = combo.currentText().strip()
        return "" if text in ("", _NONE_TRANS) else text

    def _collect_bindings(self, validate: bool = True) -> dict[str, dict] | None:
        rules: dict[str, dict] = {}
        for idx, rec in enumerate(self._rule_rows):
            key = rec["name_edit"].text().strip()
            if validate and not key:
                dialogs.show_warning(self, "设置", f"第 {idx + 1} 行的歌词组名称不能为空")
                return None
            if validate and key in rules:
                dialogs.show_warning(self, "设置", f"歌词组名称重复：{key}")
                return None
            base_rule = rec["rule"]
            styles = list(base_rule.get("styles") or ["K1", "K2"])
            mode = "single" if base_rule.get("mode") == "single" else "dual"
            no_trans = list(base_rule.get("no_trans_styles") or [])
            rules[key or f"__row_{idx}"] = {
                "mode": mode,
                "styles": styles,
                "no_trans_styles": no_trans,
                "trans_styles": [settings.derive_translation_style(s) for s in styles],
                "countdown": bool(rec["chk_cd"].isChecked()),
            }
        return rules

    def _collect_params(self) -> dict:
        res = [1920, 1080] if self.play_res.currentIndex() == 0 else [2560, 1440]
        style = copy.deepcopy(getattr(self, "_template_style_edit", None)
                             or template_params.default_params())
        style["furigana_offset"] = int(self.spin_furigana_offset.value())
        return {
            "advance": int(self.spins["advance"].value()),
            "extend": int(self.spins["extend"].value()),
            "sep": int(self.spins["sep"].value()),
            "countdown": bool(self.chk_countdown.isChecked()),
            "countdown_text": self.countdown_edit.text().strip() or "●●●",
            "play_res": res,
            "singer_color": bool(self.chk_singer.isChecked()),
            "furigana_offset": int(self.spin_furigana_offset.value()),
            "template_style": template_params.normalize_params(style),
        }

    def _collect_render_defaults(self) -> dict:
        return {
            "encoder": self.cmb_def_encoder.currentData() or "nvenc",
            "codec": self.cmb_def_codec.currentData() or "hevc",
            "depth": int(self.cmb_def_depth.currentData() or 8),
            "preset": self.cmb_def_preset.currentData() or "quality",
            "rate_mode": self.cmb_def_rate_mode.currentData() or "vbr",
            "bitrate": int(self.spin_def_bitrate.value()),
            "vbr_quality": int(self.spin_def_vbr_quality.value()),
            "decode": self.cmb_decode.currentData() or "hw",
            "export_cover": bool(self.chk_def_cover.isChecked()),
            "keep_audio": bool(self.chk_def_keep_audio.isChecked()),
        }

    def _collect_lyric_search(self) -> dict:
        sources = [
            code for code, chk in self.chk_ls_sources.items() if chk.isChecked()
        ]
        if not sources:
            sources = [s[0] for s in lyric_search.SOURCES]
        prev = settings.load_lyric_search()
        return {
            "engine": str(prev.get("engine") or "auto"),
            "lddc_dir": str(prev.get("lddc_dir") or ""),
            "sources": sources,
            "default_source": self.cmb_ls_default_src.currentData() or "all",
            "limit": int(self.spin_ls_limit.value()),
            "prefer_verbatim": bool(self.chk_ls_prefer_verbatim.isChecked()),
            "keep_timestamps": bool(self.chk_ls_keep_ts.isChecked()),
            "filter_credits": bool(self.chk_ls_filter_credits.isChecked()),
            "auto_bilingual": bool(self.chk_ls_auto_bilingual.isChecked()),
            "trans_to_simplified": bool(self.chk_ls_to_simp.isChecked()),
        }

    def _save_and_close(self) -> None:
        bindings = self._collect_bindings(validate=True)
        if bindings is None:
            return
        if self._pending_removed_styles and self.library:
            still_used: set[str] = set()
            for other in self._rule_rows:
                still_used |= self._rule_style_names(other.get("rule"))
            to_remove = self._pending_removed_styles - still_used
            if to_remove:
                before = len(self.library)
                self.library = [
                    s for s in self.library
                    if str(s.get("Name") or "").strip() not in to_remove
                ]
                if len(self.library) != before:
                    self._save_library()
            self._pending_removed_styles.clear()
        tags, default_tags = self._collect_export_tags()
        data = settings.load()
        data["auto_separate_on_open"] = bool(self.chk_auto_sep.isChecked())
        data["auto_match_singer"] = bool(self.chk_auto_singer.isChecked())
        data["reading_mode"] = self.cmb_reading_mode.currentData() or "local"
        data["align_engine"] = self.cmb_align_engine.currentData() or "milikara"
        data["gpu_device"] = self.cmb_gpu_device.currentData() or "auto"
        data["render_defaults"] = self._collect_render_defaults()
        data["export_tags"] = tags
        data["default_export_tags"] = default_tags
        data["style_groups"] = bindings
        data["template_defaults"] = self._collect_params()
        data["lyric_search"] = self._collect_lyric_search()
        data["storage"] = self._collect_storage()
        settings.save(data)
        self.saved = True
        self.accept()
