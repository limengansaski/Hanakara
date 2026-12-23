"""首页：工作区，包含项目列表与新建项目。"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QFont, QLinearGradient, QPainter,
    QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from core import projects
from . import dialogs, theme
from .theme import C
from .widgets import Card, button

DEFAULT_COVER_RATIO = 9 / 16.0     # 没有封面时按 16:9 占位


class CoverLabel(QWidget):
    """圆角封面：按原始比例完整显示，不裁切；没图时画渐变占位。"""

    def __init__(self):
        super().__init__()
        self.pix: QPixmap | None = None
        self.ratio = DEFAULT_COVER_RATIO
        self.setMinimumHeight(48)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_cover(self, path: str | None) -> None:
        self.pix = None
        self.ratio = DEFAULT_COVER_RATIO
        if path and Path(path).is_file():
            pm = QPixmap(path)
            if not pm.isNull():
                self.pix = pm
                self.ratio = max(0.2, min(2.5, pm.height() / max(1, pm.width())))
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2 or self.height() <= 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = max(1.0, min(14.0, r.width() / 2 - 0.5, r.height() / 2 - 0.5))
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.setClipPath(path)
        if self.pix:
            # 完整显示：等比缩放塞进封面区域，上下/左右多余部分只留底色，
            # 不再用 KeepAspectRatioByExpanding 裁掉封面的一半。
            scaled = self.pix.scaled(self.size(), Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            if (scaled.width() < self.width() - 2
                    or scaled.height() < self.height() - 2):
                p.fillRect(self.rect(), QColor("#EEF1F7"))
            p.drawPixmap(x, y, scaled)
        else:
            # 用「裁剪 + 矩形渐变」而不是「渐变画路径」，后者在部分 Qt 光栅后端会崩
            grad = QLinearGradient(0, 0, self.width(), self.height())
            grad.setColorAt(0, QColor("#EAF1FF"))
            grad.setColorAt(1, QColor("#F3ECFF"))
            p.fillRect(self.rect(), QBrush(grad))
            p.setPen(QColor("#9BB9F5"))
            f = QFont(self.font())
            f.setPointSize(max(18, min(30, int(self.height() * 0.22))))
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignCenter, "♪")


class StorageBarWidget(QWidget):
    """三色分段存储占用条：核心工程 / 可清理缓存 / 已导出成品。"""

    COLOR_CORE = "#94A3B8"
    COLOR_CACHE = "#3B82F6"
    COLOR_EXPORT = "#8B5CF6"

    def __init__(self):
        super().__init__()
        self.setFixedHeight(12)
        self._core = 0
        self._cache = 0
        self._export = 0

    def set_sizes(self, core: int, cache: int, export: int) -> None:
        self._core = max(0, int(core or 0))
        self._cache = max(0, int(cache or 0))
        self._export = max(0, int(export or 0))
        total = self._core + self._cache + self._export
        if total > 0:
            self.setToolTip(
                f"核心工程：{projects.format_bytes(self._core)} ({self._core * 100 / total:.1f}%)\n"
                f"可清理缓存：{projects.format_bytes(self._cache)} ({self._cache * 100 / total:.1f}%)\n"
                f"已导出成品：{projects.format_bytes(self._export)} ({self._export * 100 / total:.1f}%)"
            )
        else:
            self.setToolTip("暂无文件占用")
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2.0
        track = QPainterPath()
        track.addRoundedRect(r, rad, rad)
        p.setClipPath(track)
        p.fillRect(r, QColor("#E8ECF3"))
        total = self._core + self._cache + self._export
        if total <= 0:
            p.end()
            return
        x = r.x()
        for val, col in (
            (self._core, self.COLOR_CORE),
            (self._cache, self.COLOR_CACHE),
            (self._export, self.COLOR_EXPORT),
        ):
            if val <= 0:
                continue
            w = r.width() * (val / total)
            p.fillRect(QRectF(x, r.y(), max(2.0, w), r.height()), QColor(col))
            x += w
        p.end()


def _dot_html(text: str, color: str) -> str:
    return f'<span style="color:{color};">●</span>&nbsp;<span style="color:#1E2430;">{text}</span>'


class ProjectInfoDialog(dialogs.MiuixDialog):
    """项目信息编辑与存储占用管理弹窗。"""

    def __init__(self, item: dict, parent=None):
        self.pid = str(item.get("id") or "")
        self._orig_title = str(item.get("title") or "")
        self._orig_artist = str(item.get("artist") or "")
        self.meta_changed = False
        summary = projects.project_summary(self.pid)
        self.pdir = Path(summary.get("dir") or item.get("dir") or projects.project_dir({"id": self.pid}))

        created_ts = float(summary.get("created") or item.get("created") or 0)
        updated_ts = float(summary.get("updated") or item.get("updated") or 0)
        c_txt = time.strftime("%m-%d %H:%M", time.localtime(created_ts)) if created_ts > 0 else "—"
        u_txt = time.strftime("%m-%d %H:%M", time.localtime(updated_ts)) if updated_ts > 0 else "—"

        super().__init__(
            parent,
            title="项目信息",
            subtitle=f"创建 {c_txt} · 更新 {u_txt}",
            surface="root",
        )
        self.setMinimumWidth(560)
        self.body.setSpacing(10)

        info_card = Card("项目信息")
        info_card.v.setContentsMargins(18, 14, 18, 15)
        info_card.v.setSpacing(8)
        info_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(7)

        def _row_label(row: int, key: str, top: bool = False) -> None:
            k_lbl = QLabel(key)
            k_lbl.setStyleSheet(f"color:{C['sub']}; font-size:12px;")
            align = (Qt.AlignLeft | Qt.AlignTop) if top else (Qt.AlignLeft | Qt.AlignVCenter)
            grid.addWidget(k_lbl, row, 0, align)

        def _status_label(row: int, html: str, tooltip: str = "") -> QLabel:
            v = QLabel(html)
            v.setTextFormat(Qt.RichText)
            v.setWordWrap(True)
            v.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            v.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            v.setStyleSheet("font-size:12.5px; font-weight:500;")
            if tooltip:
                v.setToolTip(tooltip)
            grid.addWidget(v, row, 1)
            return v

        edit_qss = (
            "QLineEdit { background:#F5F6F8; border:1px solid #EAEDF3; border-radius:9px;"
            " padding:4px 10px; font-size:12.5px; font-weight:600; color:#1E2430; }"
            "QLineEdit:focus { background:#FFFFFF; border:1px solid #B7D0FF; }"
        )
        _row_label(0, "项目名字")
        self.edit_title = QLineEdit(summary.get("title") or self._orig_title)
        self.edit_title.setStyleSheet(edit_qss)
        grid.addWidget(self.edit_title, 0, 1)

        _row_label(1, "项目歌手")
        self.edit_artist = QLineEdit(summary.get("artist") or self._orig_artist)
        self.edit_artist.setStyleSheet(edit_qss)
        self.edit_artist.setPlaceholderText("未填写")
        grid.addWidget(self.edit_artist, 1, 1)

        vtype = summary.get("video_type") or "本地"
        vurl = summary.get("video_url") or ""
        vtype_text = f"{vtype}（{vurl}）" if vtype == "网络" and vurl else vtype
        _row_label(2, "视频类型")
        vtype_lbl = QLabel(vtype_text)
        vtype_lbl.setWordWrap(True)
        vtype_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        vtype_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        vtype_lbl.setStyleSheet("color:#1E2430; font-size:12.5px; font-weight:500;")
        if vurl:
            vtype_lbl.setToolTip(vurl)
        grid.addWidget(vtype_lbl, 2, 1)

        green, blue, gray = "#16A34A", "#2563EB", "#9CA3AF"
        _row_label(3, "视频状态")
        if summary["video_ready"]:
            v_html = _dot_html(f"已就绪 {projects.format_bytes(summary['video_bytes'])}", green)
        else:
            v_html = _dot_html("未就绪", gray)
        _status_label(3, v_html)

        _row_label(4, "伴奏 / 人声")
        inst_html = _dot_html(
            f"已就绪 {projects.format_bytes(summary['inst_bytes'])}" if summary["inst_ready"] else "未就绪",
            green if summary["inst_ready"] else gray,
        )
        voc_html = _dot_html(
            f"已就绪 {projects.format_bytes(summary['vocals_bytes'])}" if summary["vocals_ready"] else "未就绪",
            green if summary["vocals_ready"] else gray,
        )
        _status_label(4, f"伴奏：{inst_html}&nbsp;&nbsp;&nbsp;/&nbsp;&nbsp;&nbsp;人声：{voc_html}")

        _row_label(5, "歌词状态")
        l_n = int(summary["lyric_lines"])
        _status_label(5, _dot_html(f"已就绪 {l_n} 行" if l_n > 0 else "未就绪", green if l_n > 0 else gray))

        _row_label(6, "注音状态")
        r_n = int(summary["ruby_count"])
        _status_label(6, _dot_html(f"已就绪 {r_n} 个注音" if r_n > 0 else "未就绪", green if r_n > 0 else gray))

        _row_label(7, "逐字歌词")
        k_n = int(summary["karaoke_lines"])
        _status_label(7, _dot_html(f"已就绪 {k_n} 行" if k_n > 0 else "未就绪", green if k_n > 0 else gray))

        styles_list = summary.get("template_styles") or []
        _row_label(8, "模板状态", top=bool(styles_list))
        tpl_ready_html = _dot_html("已就绪" if summary["template_ready"] else "未就绪", green if summary["template_ready"] else gray)
        tpl_app_html = _dot_html("已应用" if summary["template_applied"] else "未应用", blue if summary["template_applied"] else gray)
        tpl_html = f"{tpl_ready_html}&nbsp;&nbsp;&nbsp;{tpl_app_html}"
        if styles_list:
            tpl_html += f'<div style="color:#6B7280; font-size:11.5px; margin-top:2px;">使用样式：{" / ".join(styles_list)}</div>'
        _status_label(8, tpl_html)

        _row_label(9, "翻译状态")
        tr_ready_html = _dot_html("已就绪" if summary["trans_ready"] else "无翻译", green if summary["trans_ready"] else gray)
        tr_app_html = _dot_html("已应用" if summary["trans_applied"] else "未应用", blue if summary["trans_applied"] else gray)
        _status_label(9, f"{tr_ready_html}&nbsp;&nbsp;&nbsp;{tr_app_html}")

        _row_label(10, "使用特效")
        effects = summary.get("effects") or []
        if effects:
            eff_html = "&nbsp;&nbsp; ".join(_dot_html(name, blue) for name in effects)
        else:
            eff_html = _dot_html("无", gray)
        _status_label(10, eff_html)

        _row_label(11, "导出状态")
        self.lbl_export_status = _status_label(11, "")

        grid.setColumnStretch(1, 1)
        info_card.v.addLayout(grid)
        self.body.addWidget(info_card)

        size_card = Card("存储占用")
        size_card.v.setContentsMargins(18, 14, 18, 15)
        size_card.v.setSpacing(6)
        size_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.storage_bar = StorageBarWidget()
        size_card.v.addWidget(self.storage_bar)

        self.lbl_size_total = QLabel("")
        self.lbl_size_total.setTextFormat(Qt.RichText)
        self.lbl_size_total.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.lbl_size_total.setStyleSheet("font-size:13px; color:#1E2430; padding-top:2px;")
        size_card.v.addWidget(self.lbl_size_total)

        self.lbl_size_parts = QLabel("")
        self.lbl_size_parts.setTextFormat(Qt.RichText)
        self.lbl_size_parts.setWordWrap(True)
        self.lbl_size_parts.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.lbl_size_parts.setStyleSheet("font-size:12px; color:#4A5160;")
        size_card.v.addWidget(self.lbl_size_parts)
        self.body.addWidget(size_card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_open = button("打开文件夹", "Secondary")
        self.btn_open.setToolTip(str(self.pdir))
        self.btn_open.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.pdir)))
        )
        btn_row.addWidget(self.btn_open)
        btn_row.addStretch(1)
        self.btn_clean = button("清理缓存", "Secondary")
        self.btn_clean.clicked.connect(self._clean_cache)
        self.btn_clean_exports = button("清理成品", "Secondary")
        self.btn_clean_exports.clicked.connect(self._clean_exports)
        btn_save = button("保存并关闭", "Primary")
        btn_save.clicked.connect(self._save_and_close)
        btn_row.addWidget(self.btn_clean)
        btn_row.addWidget(self.btn_clean_exports)
        btn_row.addWidget(btn_save)
        self.body.addLayout(btn_row)

        self._refresh()
        self.adjustSize()

    def _refresh(self) -> None:
        st = projects.storage_stats(self.pid)
        total = int(st["total_bytes"])
        core = int(st["core_bytes"])
        cleanable = int(st["cleanable_bytes"])
        export_b = int(st["export_bytes"])
        export_n = len(st.get("export_paths") or [])

        self.storage_bar.set_sizes(core, cleanable, export_b)
        self.lbl_size_total.setText(f"<b>总大小 {projects.format_bytes(total)}</b>")
        self.lbl_size_parts.setText(
            f"<span style='color:{StorageBarWidget.COLOR_CORE};'>●</span> 核心 {projects.format_bytes(core)}"
            f"&nbsp;&nbsp;&nbsp;&nbsp;<span style='color:{StorageBarWidget.COLOR_CACHE};'>●</span> 可清理缓存 {projects.format_bytes(cleanable)}"
            f"&nbsp;&nbsp;&nbsp;&nbsp;<span style='color:{StorageBarWidget.COLOR_EXPORT};'>●</span> 已导出成品 {projects.format_bytes(export_b)}"
        )
        if export_n > 0:
            self.lbl_export_status.setText(_dot_html(f"已导出 {export_n} 个成品（{projects.format_bytes(export_b)}）", "#8B5CF6"))
        else:
            self.lbl_export_status.setText(_dot_html("未导出", "#9CA3AF"))

        self.btn_clean.setEnabled(cleanable > 0)
        self.btn_clean_exports.setEnabled(export_n > 0)

    def _save_and_close(self) -> None:
        new_title = self.edit_title.text().strip()
        new_artist = self.edit_artist.text().strip()
        if new_title and (new_title != self._orig_title or new_artist != self._orig_artist):
            proj = projects.load(self.pid)
            if isinstance(proj, dict):
                meta = proj.setdefault("meta", {})
                meta["title"] = new_title
                meta["artist"] = new_artist
                projects.save(proj)
                self.meta_changed = True
        self.accept()

    def _clean_cache(self) -> None:
        res = projects.cleanup_cache(self.pid)
        freed = int(res.get("freed_bytes") or 0)
        self._refresh()
        self.adjustSize()
        if freed > 0:
            dialogs.show_info(self, "清理完成", f"已释放 {projects.format_bytes(freed)} 缓存空间。")
        elif res.get("failed"):
            dialogs.show_warning(self, "清理提示", "部分缓存文件正在使用中，未能全部清理。")

    def _clean_exports(self) -> None:
        st = projects.storage_stats(self.pid)
        count = len(st.get("export_paths") or [])
        size = int(st.get("export_bytes") or 0)
        if count <= 0:
            return
        if not dialogs.ask_confirm(
                self,
                "清理导出成品",
                f"确定删除该项目根目录下已导出的 {count} 个成品文件（共 {projects.format_bytes(size)}）？\n核心工程文件与字幕均会保留。",
                ok_text="确认删除",
                danger=True,
        ):
            return
        res = projects.cleanup_exports(self.pid)
        freed = int(res.get("freed_bytes") or 0)
        self._refresh()
        self.adjustSize()
        if freed > 0:
            dialogs.show_info(self, "清理完成", f"已删除 {res.get('removed_files', 0)} 个成品文件，释放 {projects.format_bytes(freed)}。")
        elif res.get("failed"):
            dialogs.show_warning(self, "清理提示", "部分成品文件正在使用中，未能全部删除。")


class ProjectCard(QFrame):
    clicked = Signal(str)
    deleteRequested = Signal(str)
    metaChanged = Signal()

    def __init__(self, item: dict):
        super().__init__()
        self.item = dict(item)
        self.pid = item["id"]
        self.setObjectName("ProjectCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(220)
        self.setAttribute(Qt.WA_Hover)
        self._hover = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 12)
        lay.setSpacing(6)

        self.cover = CoverLabel()
        self.cover.set_cover(item.get("cover"))
        lay.addWidget(self.cover)

        title = QLabel(item["title"])
        title.setObjectName("ProjectTitle")
        title.setWordWrap(False)
        title.setToolTip(item["title"])
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(title)

        artist = item.get("artist") or "未知歌手"
        when = time.strftime("%m-%d %H:%M", time.localtime(item.get("updated") or time.time()))
        meta = QLabel(f"{artist} · {when}")
        meta.setObjectName("ProjectMeta")
        meta.setToolTip(f"文件夹：{item.get('dir', '')}")
        meta.setMinimumWidth(0)
        meta.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(meta)

        self._cover_ratio = self.cover.ratio
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)

    def _context_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        info = menu.addAction("项目信息")
        menu.addSeparator()
        delete = menu.addAction("删除项目")
        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen is info:
            dlg = ProjectInfoDialog(self.item, self.window())
            dlg.exec()
            if dlg.meta_changed:
                self.metaChanged.emit()
        elif chosen is delete:
            self.deleteRequested.emit(self.pid)

    def prepare_width(self, width: int) -> None:
        """布局前先按列宽把封面高度算好，避免第一帧行高跳一下。"""
        height = max(48, int(round(max(40, int(width) - 20) * self.cover.ratio)))
        if self.cover.minimumHeight() != height or self.cover.maximumHeight() != height:
            self.cover.setFixedHeight(height)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        width = max(40, self.width() - 20)      # 卡片左右 10px 内边距
        height = max(48, int(round(width * self.cover.ratio)))
        if self.cover.height() != height:
            self.cover.setFixedHeight(height)

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2 or self.height() <= 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = max(1.0, min(20.0, r.width() / 2 - 0.5, r.height() / 2 - 0.5))
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.fillPath(path, QColor("#FCFDFF") if self._hover else QColor("#FFFFFF"))
        p.setPen(QPen(QColor("#C9DCFF") if self._hover else QColor("#E9ECF2"), 1))
        p.drawPath(path)
        p.end()

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.pid)
        super().mouseReleaseEvent(e)


class HomePage(QWidget):
    newRequested = Signal()
    openRequested = Signal(str)
    deleteRequested = Signal(str)

    CARD_TARGET_WIDTH = 420       # 目标卡片宽度：窗口变宽就多排一列，变窄就少排
    CARD_GAP = 14

    def __init__(self):
        super().__init__()
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(14)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(4)
        title = QLabel("工作区")
        title.setObjectName("HomeTitle")
        self.sub = QLabel("还没有项目")
        self.sub.setObjectName("HomeSub")
        col.addWidget(title)
        col.addWidget(self.sub)
        head.addLayout(col, 1)
        self.btn_new = button("新建项目", "Primary")
        head.addWidget(self.btn_new, 0, Qt.AlignTop)
        root.addLayout(head)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.host = QWidget()
        self.grid = QGridLayout(self.host)
        self.grid.setContentsMargins(2, 2, 8, 8)
        self.grid.setHorizontalSpacing(self.CARD_GAP)
        self.grid.setVerticalSpacing(self.CARD_GAP)
        self.grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.scroll.setWidget(self.host)
        root.addWidget(self.scroll, 1)

        self.empty = QLabel("还没有项目。点右上角「新建项目」开始，或者把已有的时间戳文件夹放进 projects 目录。")
        self.empty.setStyleSheet(f"color:{C['sub']}; font-size:12.5px; padding:28px 8px;")
        self.empty.setAlignment(Qt.AlignCenter)
        root.addWidget(self.empty)

        self._cards: list[ProjectCard] = []
        self._cols = 0
        self.scroll.viewport().installEventFilter(self)
        self.btn_new.clicked.connect(self.newRequested.emit)

    # ------------------------------------------------------------------ 布局
    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.scroll.viewport() and event.type() == QEvent.Resize:
            self._relayout()
        return super().eventFilter(obj, event)

    def _available_width(self) -> int:
        width = self.scroll.viewport().width()
        if width <= 0:
            width = self.width()
        margins = self.grid.contentsMargins()
        return max(1, width - margins.left() - margins.right())

    def _column_count(self) -> int:
        gap = max(0, self.grid.horizontalSpacing())
        return max(1, int(round((self._available_width() + gap) /
                                float(self.CARD_TARGET_WIDTH + gap))))

    def _relayout(self) -> None:
        if not self._cards:
            self._cols = 0
            return
        cols = self._column_count()
        if cols == self._cols:
            return
        gap = max(0, self.grid.horizontalSpacing())
        width = self._available_width()
        col_width = max(120, (width - gap * (cols - 1)) // cols)
        old_cols = max(self._cols, self.grid.columnCount())
        while self.grid.count():
            self.grid.takeAt(0)
        for c in range(old_cols):
            self.grid.setColumnStretch(c, 0)
        for card in self._cards:
            card.prepare_width(col_width)
        for i, card in enumerate(self._cards):
            self.grid.addWidget(card, i // cols, i % cols)
        for c in range(cols):
            self.grid.setColumnStretch(c, 1)
        self._cols = cols

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._relayout()

    # ------------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._cards = []
        self._cols = 0

        items = projects.list_projects()
        self.sub.setText(f"{len(items)} 个项目" if items else "还没有项目")
        self.empty.setVisible(not items)
        self.scroll.setVisible(bool(items))

        for item in items:
            card = ProjectCard(item)
            card.clicked.connect(self.openRequested.emit)
            card.deleteRequested.connect(self.deleteRequested.emit)
            card.metaChanged.connect(self.refresh)
            self._cards.append(card)
        self._relayout()
