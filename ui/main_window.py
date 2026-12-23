"""主窗口：工作区首页 ⇄ 项目工作台。"""
from __future__ import annotations

import copy
import shutil
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QShortcut, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSizeGrip, QSizePolicy, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget,
)

from core import alignment, pipeline, projects, singers, storage, template as template_core, template_library
from core.jobs import Job
from ui import dialogs, theme
from ui.auto_align_page import AutoAlignPage
from ui.home import HomePage
from ui.lyric_editor import LyricEditorPage
from ui.new_project import NewProjectDialog
from ui.pages import StagePage  # noqa: F401 保留旧阶段页类，当前未挂到 ⑥
from ui.reading_page import ReadingPage
from ui.render_page import RenderPage
from ui.template_page import TemplatePage
from ui.timing_editor import TimingPage
from ui.theme import C
from ui.widgets import Chip, StepItem, Toast, button

ORDER = [s["id"] for s in pipeline.STAGES]


def _load_pages(project: dict) -> list[dict]:
    """兼容 v0.5/v0.6 的 pages 格式，统一成 {name, original, translation}。"""
    raw = project["lyrics"].get("raw") or ""
    pages = project["lyrics"].get("pages") or []
    out: list[dict] = []
    for pg in pages:
        if "original" in pg or "translation" in pg:
            rec = {"name": pg.get("name") or "原词",
                   "original": pg.get("original") or "",
                   "translation": pg.get("translation") or "",
                   "combined": pg.get("combined") or ""}
        else:
            rec = {"name": pg.get("name") or "原词",
                   "original": pg.get("text") or "",
                   "translation": "", "combined": ""}
        if pg.get("verbatim"):
            rec["verbatim"] = copy.deepcopy(pg["verbatim"])
        out.append(rec)
    # 旧版「原词 + 译词」两页 → 合成一页的原词/翻译
    if len(out) >= 2 and out[1]["name"].startswith("译词") and not out[0]["translation"]:
        out[0]["translation"] = out[1]["original"]
        out.pop(1)
    if not out:
        out = [{"name": "主词", "original": raw, "translation": "", "combined": ""}]
    elif raw and not out[0]["original"]:
        out[0]["original"] = raw
    out[0]["name"] = "主词"
    return out


class TitleBar(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.setObjectName("TitleBar")
        self.setFixedHeight(48)
        self._drag = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 12, 4)
        lay.setSpacing(8)

        self.back = button("‹ 工作区", "Ghost")
        self.back.hide()
        lay.addWidget(self.back)

        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background:{C['accent']}; border-radius:5px;")
        lay.addWidget(dot)

        self.name = QLabel("Hanakara")
        self.name.setObjectName("AppName")
        lay.addWidget(self.name)

        self.ver = QLabel("v0.0.5.2")
        self.ver.setObjectName("AppVer")
        lay.addWidget(self.ver)
        lay.addStretch(1)

        self.btn_edit = button("编辑", "Ghost")
        self.btn_edit.hide()
        self.btn_settings = button("设置", "Ghost")
        self.btn_data = button("数据", "Ghost")
        self.btn_log = button("日志", "Ghost")
        self.btn_reset = button("重置", "Ghost")
        self.btn_reset.hide()
        lay.addWidget(self.btn_edit)
        lay.addWidget(self.btn_settings)
        lay.addWidget(self.btn_data)
        lay.addWidget(self.btn_log)
        lay.addWidget(self.btn_reset)
        lay.addSpacing(4)

        for text, kind, slot in (
            ("—", "window", win.showMinimized),
            ("□", "window", win.toggle_max),
            ("✕", "close", win.close),
        ):
            b = button(text, kind)
            b.clicked.connect(slot)
            lay.addWidget(b)

    # ------------------------------------------------------------ 状态
    def set_project(self, label: str | None) -> None:
        self._full = label or "Hanakara"
        self.ver.setVisible(label is None)
        self.back.setVisible(label is not None)
        self.btn_edit.setVisible(label is not None)
        self.btn_reset.setVisible(label is not None)
        self._apply_elide()

    def _apply_elide(self) -> None:
        fm = self.name.fontMetrics()
        avail = max(160, min(self.width() // 2 - 230, self.width() - 420))
        self.name.setText(fm.elidedText(getattr(self, "_full", "Hanakara"),
                                        Qt.ElideRight, avail))
        self.name.setToolTip(getattr(self, "_full", ""))

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._apply_elide()

    # ------------------------------------------------------------ 拖动
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.win.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is not None and e.buttons() & Qt.LeftButton and not self.win.isMaximized():
            self.win.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None

    def mouseDoubleClickEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.win.toggle_max()


class LogDialog(dialogs.MiuixDialog):
    def __init__(self, parent, lines: list[str]):
        super().__init__(parent, title="运行日志", subtitle="最近 500 条运行记录",
                         surface="root", resizable=True)
        self.resize(760, 480)
        edit = QPlainTextEdit()
        edit.setObjectName("Log")
        edit.setReadOnly(True)
        edit.setPlainText("\n".join(lines[-500:]))
        self.body.addWidget(edit, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = button("关闭", "Primary")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        self.body.addLayout(row)


class _FindReplaceDialog(dialogs.MiuixDialog):
    """当前页面文本查找与替换弹窗。"""

    def __init__(self, parent, editor, *, replace_mode: bool = False):
        super().__init__(
            parent,
            title="查找与替换" if replace_mode else "查找",
            surface="root",
            resizable=False,
        )
        self.resize(440, 220 if replace_mode else 170)
        self._editor = editor
        self._replace_mode = replace_mode

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)

        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("输入查找内容…")
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("输入替换为的内容…")
        self.chk_case = QCheckBox("区分大小写")

        grid.addWidget(QLabel("查找"), 0, 0)
        grid.addWidget(self.find_edit, 0, 1)
        self.lbl_replace = QLabel("替换")
        grid.addWidget(self.lbl_replace, 1, 0)
        grid.addWidget(self.replace_edit, 1, 1)
        grid.addWidget(self.chk_case, 2, 1)
        grid.setColumnStretch(1, 1)
        self.body.addLayout(grid)

        if not replace_mode:
            self.lbl_replace.hide()
            self.replace_edit.hide()

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:#7E8594; font-size:12px;")
        self.body.addWidget(self.lbl_status)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self.btn_find = button("查找下一个", "Primary" if not replace_mode else "Secondary")
        self.btn_replace = button("替换", "Secondary")
        self.btn_replace_all = button("全部替换", "Primary")
        self.btn_close = button("关闭", "Ghost")
        self.btn_find.clicked.connect(self.find_next)
        self.btn_replace.clicked.connect(self.replace_one)
        self.btn_replace_all.clicked.connect(self.replace_all)
        self.btn_close.clicked.connect(self.close)
        self.find_edit.returnPressed.connect(self.find_next)
        btns.addWidget(self.btn_find)
        if replace_mode:
            ro = self._editor is not None and self._editor.isReadOnly()
            self.btn_replace.setEnabled(not ro)
            self.btn_replace_all.setEnabled(not ro)
            self.replace_edit.setEnabled(not ro)
            btns.addWidget(self.btn_replace)
            btns.addWidget(self.btn_replace_all)
        else:
            self.btn_replace.hide()
            self.btn_replace_all.hide()
        btns.addWidget(self.btn_close)
        self.body.addLayout(btns)

    def _case_sensitive(self) -> bool:
        return self.chk_case.isChecked()

    def find_next(self) -> bool:
        needle = self.find_edit.text()
        ed = self._editor
        if not needle or ed is None:
            return False
        if isinstance(ed, QLineEdit):
            text = ed.text()
            cs = self._case_sensitive()
            hay = text if cs else text.lower()
            sub = needle if cs else needle.lower()
            start = max(0, ed.selectionStart() + len(ed.selectedText()) if ed.hasSelectedText() else ed.cursorPosition())
            idx = hay.find(sub, start)
            if idx < 0 and start > 0:
                idx = hay.find(sub, 0)
            if idx >= 0:
                ed.setSelection(idx, len(needle))
                self.lbl_status.setText("")
                return True
            self.lbl_status.setText("未找到匹配内容")
            return False

        flags = QTextDocument.FindFlag(0)
        if self._case_sensitive():
            flags |= QTextDocument.FindCaseSensitively
        if ed.find(needle, flags):
            self.lbl_status.setText("")
            return True
        cur = ed.textCursor()
        cur.movePosition(QTextCursor.Start)
        ed.setTextCursor(cur)
        if ed.find(needle, flags):
            self.lbl_status.setText("已从头继续查找")
            return True
        self.lbl_status.setText("未找到匹配内容")
        return False

    def replace_one(self) -> bool:
        needle = self.find_edit.text()
        repl = self.replace_edit.text()
        ed = self._editor
        if not needle or ed is None or ed.isReadOnly():
            return False
        if isinstance(ed, QLineEdit):
            sel = ed.selectedText()
            same = (sel == needle) if self._case_sensitive() else (sel.lower() == needle.lower())
            if same:
                start = ed.selectionStart()
                txt = ed.text()
                ed.setText(txt[:start] + repl + txt[start + len(sel):])
                ed.setSelection(start, len(repl))
            return self.find_next()
        cur = ed.textCursor()
        sel = cur.selectedText()
        same = (sel == needle) if self._case_sensitive() else (sel.lower() == needle.lower())
        if same and cur.hasSelection():
            cur.insertText(repl)
            ed.setTextCursor(cur)
        return self.find_next()

    def replace_all(self) -> int:
        needle = self.find_edit.text()
        repl = self.replace_edit.text()
        ed = self._editor
        if not needle or ed is None or ed.isReadOnly():
            return 0
        if isinstance(ed, QLineEdit):
            txt = ed.text()
            if self._case_sensitive():
                cnt = txt.count(needle)
                if cnt:
                    ed.setText(txt.replace(needle, repl))
            else:
                low, sub = txt.lower(), needle.lower()
                out, i, cnt = [], 0, 0
                while True:
                    pos = low.find(sub, i)
                    if pos < 0:
                        out.append(txt[i:])
                        break
                    out.append(txt[i:pos])
                    out.append(repl)
                    i = pos + len(needle)
                    cnt += 1
                if cnt:
                    ed.setText("".join(out))
            self.lbl_status.setText(f"已替换 {cnt} 处")
            return cnt
        txt = ed.toPlainText()
        if self._case_sensitive():
            cnt = txt.count(needle)
            new_txt = txt.replace(needle, repl)
        else:
            low, sub = txt.lower(), needle.lower()
            out, i, cnt = [], 0, 0
            while True:
                pos = low.find(sub, i)
                if pos < 0:
                    out.append(txt[i:])
                    break
                out.append(txt[i:pos])
                out.append(repl)
                i = pos + len(needle)
                cnt += 1
            new_txt = "".join(out)
        if cnt:
            cur = ed.textCursor()
            cur.beginEditBlock()
            cur.select(QTextCursor.Document)
            cur.insertText(new_txt)
            cur.endEditBlock()
        self.lbl_status.setText(f"已替换 {cnt} 处")
        return cnt


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.project: dict | None = None
        self._log: list[str] = []
        self._job: Job | None = None
        self._stage_pages: dict = {}
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []
        self._last_project_snap: dict | None = None
        self._restoring_undo: bool = False

        self.setWindowTitle("Hanakara")
        self.setMinimumSize(1180, 720)
        self.resize(1500, 920)
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)

        self._build()
        self._wire()
        self._bootstrap()
        self._note("v0.0.5.2：Hanakara 桌面版")

    # ------------------------------------------------------------ 构建
    def _build(self) -> None:
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(14, 14, 14, 14)

        self.root = QFrame()
        self.root.setObjectName("Root")
        self.outer.addWidget(self.root)

        lay = QVBoxLayout(self.root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.titlebar = TitleBar(self)
        lay.addWidget(self.titlebar)

        body = QHBoxLayout()
        body.setContentsMargins(12, 4, 12, 8)
        body.setSpacing(12)

        self.sidebar = QWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(214)
        side_lay = QVBoxLayout(self.sidebar)
        side_lay.setContentsMargins(6, 6, 6, 6)
        side_lay.setSpacing(6)

        short = {"edit": "导入并编辑", "reading": "本地 / 在线",
                 "autoalign": "MiliKara / FA-Kara", "align": "逐行校对",
                 "sub": "生成 ASS", "render": "硬字幕 / 双音轨"}
        self.steps: dict[str, StepItem] = {}
        for i, st in enumerate(pipeline.STAGES):
            title = st["label"].split(" ", 1)[-1]
            item = StepItem(st["id"], str(i + 1), title, short.get(st["id"], ""))
            self.steps[st["id"]] = item
            side_lay.addWidget(item)
        side_lay.addStretch(1)
        self.env_chip = Chip("检测环境…", "normal")
        side_lay.addWidget(self.env_chip, 0, Qt.AlignLeft)
        self.sidebar.hide()
        body.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.home = HomePage()
        self.stack.addWidget(self.home)

        self.edit_page = LyricEditorPage()
        self.reading_page = ReadingPage()
        self.auto_page = AutoAlignPage()
        self.align_page = TimingPage()
        self.template_page = TemplatePage()
        self.render_page = RenderPage()
        self._stage_pages = {}

        for page in (self.edit_page, self.reading_page, self.auto_page,
                     self.align_page, self.template_page, self.render_page):
            self.stack.addWidget(self._wrap(page))
        body.addWidget(self.stack, 1)
        lay.addLayout(body, 1)

        status = QWidget()
        status.setFixedHeight(42)
        s_lay = QHBoxLayout(status)
        s_lay.setContentsMargins(20, 0, 12, 8)
        s_lay.setSpacing(10)
        self.status_left = QLabel("")
        self.status_left.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        self.saved_label = QLabel("")
        self.saved_label.setStyleSheet(f"color:{C['faint']}; font-size:11px;")
        self.status_right = QLabel("")
        self.status_right.setStyleSheet(f"color:{C['faint']}; font-size:11.5px;")
        s_lay.addWidget(self.status_left)
        s_lay.addWidget(self.saved_label)
        s_lay.addStretch(1)
        s_lay.addWidget(self.status_right)
        s_lay.addWidget(QSizeGrip(status), 0, Qt.AlignBottom | Qt.AlignRight)
        lay.addWidget(status)

        self.toast = Toast(self.root)
        self.toast.hide()

        for i, key in enumerate(ORDER, start=1):
            sc = QShortcut(QKeySequence(f"Ctrl+{i}"), self)
            sc.activated.connect(lambda k=key: self.show_step(k))

    def _wrap(self, page: QWidget) -> QScrollArea:
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sa.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setAutoFillBackground(False)
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(10, 8, 12, 8)
        page.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lay.addWidget(page, 1)
        sa.setWidget(holder)
        return sa

    # ------------------------------------------------------------ 接线
    def _wire(self) -> None:
        for key, item in self.steps.items():
            item.clicked.connect(self.show_step)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(420)
        self._timer.timeout.connect(self._commit_text)

        self.edit_page.edited.connect(lambda _t: self._timer.start())
        self.edit_page.edited.connect(self._update_stats_now)
        self.edit_page.notified.connect(self._toast)
        self.edit_page.saveRequested.connect(self._save_now)
        self.edit_page.nextRequested.connect(self._next_step)
        self.reading_page.nextRequested.connect(self._on_reading_next)
        self.reading_page.autosaveRequested.connect(self._on_reading_autosave)
        self.reading_page.notified.connect(self._toast)

        self.align_page.autosaveRequested.connect(self._on_align_autosave)
        self.align_page.notified.connect(self._toast)
        self.align_page.nextRequested.connect(self._on_align_next)

        self.auto_page.nextRequested.connect(self._on_auto_next)
        self.auto_page.skipRequested.connect(self._on_auto_next)
        self.auto_page.notified.connect(self._toast)
        self.auto_page.finished.connect(self._on_auto_done)
        self.auto_page.issueActivated.connect(self._on_auto_issue)
        self.auto_page.manualRequested.connect(self._on_auto_manual)
        self.auto_page.restoreAlignRequested.connect(self._on_align_restore_backup)
        self.align_page.returnToAutoRequested.connect(
            self._on_align_return_auto)

        self.template_page.nextRequested.connect(self._on_sub_next)
        self.template_page.notified.connect(self._toast)
        self.template_page.finished.connect(self._on_sub_done)
        self.template_page.templateChanged.connect(self._on_template_changed)
        self.template_page.editLineRequested.connect(self._on_template_edit_line)
        self.template_page.dataChanged.connect(self._refresh)
        self.template_page.groupsChanged.connect(self._on_groups_changed)
        if hasattr(self.align_page, "groupsChanged"):
            self.align_page.groupsChanged.connect(self._on_groups_changed)

        self.render_page.notified.connect(self._toast)
        self.render_page.finished.connect(self._on_render_done)
        self.render_page.sepProgress.connect(self._on_sep_progress)
        self.render_page.sepDone.connect(self._on_sep_done)
        self.render_page.sepFailed.connect(self._on_sep_failed)
        self.render_page.manageTagsRequested.connect(lambda: self._open_settings("render"))

        # 文本框改动实时落盘，180ms 合并写盘，避免每个键都写磁盘
        self._edit_pages_dirty = False
        self._pages_timer = QTimer(self)
        self._pages_timer.setSingleShot(True)
        self._pages_timer.setInterval(180)
        self._pages_timer.timeout.connect(self._commit_pages)
        self.edit_page.pagesChanged.connect(self._on_edit_pages_changed)

        self.titlebar.btn_edit.clicked.connect(self._open_edit_menu)
        self.titlebar.btn_settings.clicked.connect(lambda: self._open_settings())
        self.titlebar.btn_log.clicked.connect(self._show_log)
        self.titlebar.btn_data.clicked.connect(self._open_data)
        self.titlebar.btn_reset.clicked.connect(self._reset_project)
        self.titlebar.back.clicked.connect(self._go_home)

        self._sc_find = QShortcut(QKeySequence("Ctrl+F"), self)
        self._sc_find.setContext(Qt.WindowShortcut)
        self._sc_find.activated.connect(lambda: self._open_find_replace(replace_mode=False))
        self._sc_replace = QShortcut(QKeySequence("Ctrl+H"), self)
        self._sc_replace.setContext(Qt.WindowShortcut)
        self._sc_replace.activated.connect(lambda: self._open_find_replace(replace_mode=True))

        self.home.newRequested.connect(self._new_project)
        self.home.openRequested.connect(self._open_project)
        self.home.deleteRequested.connect(self._delete_project)

    # ------------------------------------------------------------ 启动
    def _bootstrap(self) -> None:
        self._go_home()
        ff = shutil.which("ffmpeg")
        self.env_chip.setText("ffmpeg 就绪" if ff else "ffmpeg 缺失")
        self.env_chip.set_variant("ok" if ff else "warn")
        self.status_right.setText(f"Python 运行时已内嵌 · 数据 {storage.DATA}")
        self.status_right.setToolTip(
            f"{storage.REASON}\n{storage.DATA}\n数据与程序分离，更新 exe 不会清空工程")
        if storage.REASON.startswith("程序目录"):
            self._toast("警告：数据目录回退到程序目录，更新可能丢工程")

    def _note(self, msg: str) -> None:
        self._log.append(f"{time.strftime('%H:%M:%S')}  {msg}")

    def _toast(self, text: str) -> None:
        if hasattr(self, "toast"):
            self.toast.show_text(text)

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        if hasattr(self, "toast"):
            self.toast.reposition()

    # ------------------------------------------------------------ 导航
    def _shutdown_all_pages(self, *, final: bool = False) -> None:
        self.edit_page.online_panel.shutdown()
        self.reading_page.flush_autosave()
        self.reading_page.shutdown()
        self.auto_page.shutdown()
        self.align_page.shutdown(final=final)
        self.template_page.shutdown()
        self.render_page.shutdown()

    def _go_home(self) -> None:
        if self.project:
            self._shutdown_all_pages(final=False)
            self._commit_text()
            self._commit_pages()
        self._stop_edit_timers()
        self.project = None
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._last_project_snap = None
        self.home.refresh()
        self.stack.setCurrentIndex(0)
        self.stack.update()
        self.root.update()
        self.sidebar.hide()
        self.titlebar.set_project(None)
        self.setWindowTitle("Hanakara")
        self.status_left.setText("选择已有项目，或新建一个")

    def _open_project(self, pid: str) -> None:
        p = projects.load(pid)
        if not p:
            self._note(f"项目 {pid} 读取失败")
            return
        try:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            QApplication.processEvents()
            copied = projects.ensure_local_media(p)
        except OSError as exc:
            copied = False
            self._note(f"视频复制到项目文件夹失败：{exc}")
        finally:
            QApplication.restoreOverrideCursor()
        if (p.get("source") or {}).get("kind") != "local":
            try:
                aspect_res = projects.ensure_project_video_aspect(p)
                if aspect_res and aspect_res.get("status") == "adapted":
                    projects.save(p)
                elif aspect_res and aspect_res.get("status") == "failed":
                    self._note("视频画布适配失败，已回退原视频："
                               + str(aspect_res.get("error") or ""))
            except Exception as exc:  # noqa: BLE001
                self._note(f"视频画布检测失败：{exc}")
        if ((p.get("source") or {}).get("aspect") or {}).get("status") == "adapted":
            self._note("视频画布已适配 16:9 黑边")
        self.project = p
        # 单演唱者工程：打开时把默认演唱者落实到行/音；多人行则清空行级。
        if singers.ensure_project_actors(p):
            try:
                projects.save(p)
            except OSError:
                pass
        meta = p["meta"]
        pages = _load_pages(p)
        self.edit_page.set_pages(pages)
        self._stop_edit_timers()
        self.edit_page.set_search_hint(meta.get("title", ""), meta.get("artist", ""))
        self.edit_page.set_language_mode(p["lyrics"].get("language_mode", "bilingual"))
        self.reading_page.set_project(p, pages, p["artifacts"].get("reading"))
        self.auto_page.set_project(p)
        self.align_page.set_project(p)
        self.template_page.set_project(p)
        self.render_page.set_project(p)
        self.stack.setCurrentIndex(1)
        self.sidebar.show()
        label = meta.get("title") or "未命名"
        if meta.get("artist"):
            label = f"{label} - {meta['artist']}"
        self.titlebar.set_project(label)
        self.setWindowTitle(f"{label} · Hanakara")
        self.show_step("edit")
        self._refresh()
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._last_project_snap = self._project_snapshot(p)
        self.stack.update()
        self.raise_()
        self.activateWindow()
        self._note(f"打开项目 {pid}：{label}")
        self._toast("视频已复制到项目文件夹" if copied else "已打开项目")

    def _new_project(self) -> None:
        dlg = NewProjectDialog(self)
        if dlg.exec() and dlg.project:
            self.home.refresh()
            self._open_project(dlg.project["id"])
            if getattr(dlg, "matched_singer", None):
                self._note(f"已自动加载演唱者配色：{dlg.matched_singer}")
                self._toast(f"已自动加载演唱者配色：{dlg.matched_singer}")

    def _delete_project(self, pid: str) -> None:
        p = projects.load(pid)
        if not p:
            return
        title = p["meta"].get("title") or "未命名"
        if not dialogs.ask_confirm(
                self, "删除项目",
                f"删除项目「{title}」？\n项目文件夹中的视频、封面、工程会一起删除。",
                ok_text="删除项目", danger=True):
            return
        if self.project and self.project.get("id") == pid:
            self._go_home()
        projects.delete(pid)
        self.home.refresh()
        self._note(f"已删除项目 {pid}")
        self._toast("项目已删除")

    def _update_stats_now(self, text: str) -> None:
        result = pipeline.validate_lyrics(text)
        self.edit_page.set_stats(result["stats"], result["issues"])

    def _save_now(self) -> None:
        if not self.project:
            return
        self._commit_text()
        self._commit_pages()
        self._toast("已保存")

    def _next_step(self) -> None:
        if not self.project:
            return
        self._commit_text()
        self._commit_pages()
        self.show_step("reading")

    def _stop_edit_timers(self) -> None:
        for attr in ("_timer", "_pages_timer"):
            timer = getattr(self, attr, None)
            if timer is not None and timer.isActive():
                timer.stop()
        self._edit_pages_dirty = False

    def _flush_edit_stage(self) -> None:
        if not self.project:
            return
        had_pending = (
            (hasattr(self, "_timer") and self._timer.isActive())
            or (hasattr(self, "_pages_timer") and self._pages_timer.isActive())
            or bool(getattr(self, "_edit_pages_dirty", False))
        )
        if hasattr(self, "_timer") and self._timer.isActive():
            self._timer.stop()
        if hasattr(self, "_pages_timer") and self._pages_timer.isActive():
            self._pages_timer.stop()
        if had_pending:
            self._commit_text()
            self._commit_pages()

    def _on_edit_pages_changed(self) -> None:
        self._edit_pages_dirty = True
        self._pages_timer.start()

    def _on_groups_changed(self) -> None:
        """④/⑤ 执行快速分组后统一写盘、写 ASS、标 stale、入撤销栈并反向同步 ①/②。"""
        if not self.project:
            return
        p = self.project
        self._stop_edit_timers()
        align_art = (p.get("artifacts") or {}).get("align")
        if isinstance(align_art, dict):
            try:
                align_art["ass"] = alignment.write_ass(p, align_art)
            except Exception:  # noqa: BLE001
                pass
            align_art["created"] = time.time()
            p["stages"].setdefault("align", {"status": "pending", "rev": 0, "at": None}).update(
                status="done", at=time.time())
        pipeline.mark_stale(p, "align")
        projects.save(p)
        self._capture_undo_point("快速分组")
        pages = _load_pages(p)
        self.edit_page.set_pages(pages)
        self._stop_edit_timers()
        self.reading_page.set_project(
            p, pages, (p.get("artifacts") or {}).get("reading"))
        stamp = time.strftime("%H:%M:%S")
        self.saved_label.setText(f"已保存 {stamp}")
        self.align_page.set_saved(stamp)
        self._refresh()

    def _commit_pages(self) -> None:
        if not self.project or not getattr(self, "_edit_pages_dirty", False):
            return
        self._edit_pages_dirty = False
        self.project["lyrics"]["pages"] = self.edit_page.pages_data()
        self.project["lyrics"]["language_mode"] = self.edit_page.language_mode
        projects.save(self.project)
        stamp = time.strftime("%H:%M:%S")
        self.saved_label.setText(f"已保存 {stamp}")
        self.edit_page.set_saved(stamp)

    def show_step(self, key: str) -> None:
        if not self.project or key not in ORDER:
            return
        # 离开④前先停播并结算未落盘文本，再兜底保存手动补时轴的锚点，
        # 保证紧接着刷新的 ③ 计划里已经能看到这些锚点。
        prev_stage = self._current_stage_key()
        if prev_stage == "edit" and key != "edit":
            self._flush_edit_stage()
        if prev_stage == "reading" and key != "reading":
            self.reading_page.flush_autosave()
        if key != "align" and hasattr(self, "align_page"):
            self.align_page.stop_playback()
            manual = self.align_page.manual_anchor_times()
            if manual:
                self.project.setdefault("manual_anchors", {}).update(
                    {str(k): int(v) for k, v in manual.items()})
                projects.save(self.project)
        if key != "sub":
            self.template_page.stop_preview()
        if key == "reading":
            self.reading_page.set_pages(_load_pages(self.project))
        if key == "autoalign":
            self.auto_page.set_project(self.project)
        if key == "align":
            self.align_page.set_project(self.project, reload=True)
        else:
            self.align_page.show_return_to_auto(False)
        if key == "sub":
            self.template_page.set_project(self.project)
        if key == "render":
            self.render_page.refresh_meta()
            if self.project:
                self.render_page.set_project(self.project)
        self.stack.setCurrentIndex(ORDER.index(key) + 1)
        self.stack.update()
        for k, item in self.steps.items():
            item.set_active(k == key)

    # ------------------------------------------------------------ 刷新
    def _refresh(self) -> None:
        if not self.project:
            return
        p = self.project
        v = pipeline.validate_lyrics(p["lyrics"].get("raw", ""))
        self.edit_page.set_stats(v["stats"], v["issues"])
        for st in pipeline.STAGES:
            sid = st["id"]
            status = p["stages"][sid]["status"]
            self.steps[sid].set_status(status)
            if sid in self._stage_pages:
                self._stage_pages[sid].set_status(status)
                self._stage_pages[sid].set_result(p["artifacts"].get(sid))
            if sid == "reading":
                self.reading_page.set_status(status)
            if sid == "autoalign":
                self.auto_page.set_status(status)
            if sid == "align":
                self.align_page.set_status(status)
            if sid == "sub":
                self.template_page.set_status(status)
            if sid == "render":
                self.render_page.refresh_meta()
        self.status_left.setText("")

    # ------------------------------------------------------------ 动作
    def _commit_text(self) -> None:
        if not self.project:
            return
        if hasattr(self, "_timer") and self._timer.isActive():
            self._timer.stop()
        p = self.project
        dirty = bool(getattr(self, "_edit_pages_dirty", False))
        text = self.edit_page.text()
        if not dirty:
            if p["lyrics"].get("raw", "") == text:
                self._refresh()
            return
        if p["lyrics"].get("raw", "") == text:
            self._refresh()
            return
        p["lyrics"]["raw"] = text
        p["lyrics"]["pages"] = self.edit_page.pages_data()
        p["lyrics"]["language_mode"] = self.edit_page.language_mode
        if hasattr(self, "_pages_timer") and self._pages_timer.isActive():
            self._pages_timer.stop()
        self._edit_pages_dirty = False
        st = p["stages"]["edit"]
        if text.strip():
            st["status"] = "done"
            st["rev"] += 1
            st["at"] = time.time()
            pipeline.mark_stale(p, "edit")
        else:
            st["status"] = "pending"
        projects.save(p)
        self._capture_undo_point("编辑歌词", "edit")
        stamp = time.strftime("%H:%M:%S")
        self.saved_label.setText(f"已保存 {stamp}")
        self.edit_page.set_saved(stamp)
        self._refresh()

    def _set_mode(self, mode: str) -> None:
        if not self.project:
            return
        self.project["lyrics"]["mode"] = mode
        projects.save(self.project)
        self._note(f"对齐模式 → {mode}")

    def _start_job(self, stage: str) -> None:
        if not self.project:
            return
        if self._job is not None and self._job.isRunning():
            self._note("还有任务在跑")
            return
        page = self._stage_pages[stage]
        self.project["stages"][stage]["status"] = "running"
        self._refresh()
        page.set_running(True)
        page.set_progress(0, "启动中")

        job = Job(stage, self.project, projects.workdir(self.project))
        self._job = job
        job.progressed.connect(lambda v, m: page.set_progress(v, m))
        job.logged.connect(self._note)
        job.succeeded.connect(lambda res: self._job_done(stage, res))
        job.failed.connect(lambda err: self._job_failed(stage, err))
        job.finished.connect(self._clear_job)
        job.start()

    def _clear_job(self) -> None:
        if self._job is not None:
            self._job.deleteLater()
            self._job = None

    def _job_done(self, stage: str, result: dict) -> None:
        p = self.project
        if not p:
            return
        p["stages"][stage].update(status="done", at=time.time())
        p["artifacts"][stage] = result
        pipeline.mark_stale(p, stage)
        projects.save(p)
        self._stage_pages[stage].set_running(False)
        self._stage_pages[stage].set_progress(100, "完成")
        self._note(f"{stage} 完成：{result}")
        self._toast(f"{stage} 完成")
        self._refresh()

    def _job_failed(self, stage: str, err: str) -> None:
        if not self.project:
            return
        cancelled = err == "已取消"
        self.project["stages"][stage]["status"] = "pending" if cancelled else "failed"
        projects.save(self.project)
        page = self._stage_pages[stage]
        page.set_running(False)
        page.set_progress(0, "已取消" if cancelled else "失败")
        self._note(f"{stage} {'已取消' if cancelled else '失败：' + err}")
        self._refresh()

    def _store_reading_artifact(self, artifact: dict) -> None:
        p = self.project
        p["artifacts"]["reading"] = artifact
        p["stages"]["reading"].update(status="done", at=time.time())
        pipeline.mark_stale(p, "reading")
        try:
            work = projects.workdir(p)
            work.mkdir(parents=True, exist_ok=True)
            pages = artifact.get("pages") or [{"text": artifact.get("text", "")}]
            for i, page in enumerate(pages, 1):
                name = "furigana.txt" if i == 1 else f"furigana_{i}.txt"
                (work / name).write_text(page.get("text", ""), encoding="utf-8")
        except OSError:
            pass
        projects.save(p)

    def _on_reading_autosave(self, payload: dict) -> None:
        p = self.project
        if not p:
            return
        artifact = payload.get("artifact")
        if artifact:
            # 打开工程时②页面会触发一次自动保存；内容没变就不要把下游打成 stale
            old = (p.get("artifacts") or {}).get("reading")
            same = bool(old) and all(
                old.get(key) == artifact.get(key)
                for key in ("text", "pages", "mode", "rubies", "dict"))
            if same:
                stamp = time.strftime("%H:%M:%S")
                self.saved_label.setText(f"已保存 {stamp}")
                self.reading_page.set_saved(stamp)
                return
            self._store_reading_artifact(artifact)
        else:
            projects.save(p)
        self._capture_undo_point("注音修改", "reading")
        stamp = time.strftime("%H:%M:%S")
        self.saved_label.setText(f"已保存 {stamp}")
        self.reading_page.set_saved(stamp)
        self._refresh()

    def _on_reading_next(self, artifact: dict) -> None:
        p = self.project
        if not p:
            return
        self._store_reading_artifact(artifact)
        stamp = time.strftime("%H:%M:%S")
        self.saved_label.setText(f"已保存 {stamp}")
        self.reading_page.set_saved(stamp)
        self._note("注音结果已保存，进入③自动打轴")
        self._refresh()
        self._toast("注音已保存")
        self.show_step("autoalign")

    def _on_auto_done(self, payload: dict) -> None:
        p = self.project
        if not p:
            return
        artifact = payload.get("artifact")
        meta = payload.get("meta") or {}
        now = time.time()
        p["artifacts"]["autoalign"] = meta
        if artifact:
            old_align = p["artifacts"].get("align")
            if old_align:
                p["align_backup"] = {
                    "artifact": copy.deepcopy(old_align),
                    "stage": copy.deepcopy(p["stages"].get("align") or {}),
                }
            p["artifacts"]["align"] = artifact
        old = p["stages"].get("autoalign") or {}
        p["stages"]["autoalign"] = {"status": "done", "rev": int(old.get("rev", 0)) + 1,
                                    "at": now}
        pipeline.mark_stale(p, "autoalign")
        align = p["stages"].setdefault("align", {"status": "pending", "rev": 0, "at": None})
        align.update(status="draft", at=now)
        projects.save(p)
        self._capture_undo_point("自动打轴", "autoalign")
        self._refresh()
        self.auto_page._refresh_run_state()
        self._toast(f"自动打轴完成：{meta.get('lines', 0)} 行 / {meta.get('units', 0)} 音")

    def _on_auto_next(self) -> None:
        if not self.project:
            return
        self._note("自动打轴结果已就绪，进入④编辑时轴")
        self.show_step("align")

    def _on_auto_issue(self, page_index: int, line_index: int,
                       unit_index: int) -> None:
        if not self.project:
            return
        self._note("跳到④编辑时轴的问题音节")
        self.show_step("align")
        self.align_page.reveal_line(page_index, line_index, unit_index)

    def _on_auto_manual(self, page_index: int, line_index: int) -> None:
        if not self.project:
            return
        # 手动补时轴不再把整页所有行重置成 0:00–0:05，否则会清掉之前手打过的时间，
        # 而且每切一行波形都弹回 0 秒。已有时间原样保留；切到还没打轴的下一行时，
        # ④ 行模式会自动把起点接在上一行结尾后 2 秒，见 TimingPage._chain_untimed_line。
        self._note("手动补时轴：返回后自动作为 LRC 软锚点")
        self.show_step("align")
        self.align_page.show_line_mode(page_index, line_index)

    def _on_align_return_auto(self) -> None:
        if not self.project:
            return
        manual = self.align_page.manual_anchor_times()
        if manual:
            self.project.setdefault("manual_anchors", {}).update(manual)
            projects.save(self.project)
        self.align_page.show_return_to_auto(False)
        self._note("行时间已保存为 LRC 软锚点，回到自动打轴")
        self.show_step("autoalign")

    def _on_align_restore_backup(self) -> None:
        if not self.project:
            return
        p = self.project
        backup = p.get("align_backup") or {}
        artifact = backup.get("artifact")
        if not artifact:
            return
        if not dialogs.ask_confirm(
                self, "恢复上一版时轴",
                "恢复自动打轴前的时轴？\n当前自动打轴生成的草稿会被替换。",
                ok_text="恢复时轴"):
            return
        p.setdefault("artifacts", {})["align"] = copy.deepcopy(artifact)
        stage = backup.get("stage") or {}
        if isinstance(stage, dict) and stage:
            p.setdefault("stages", {})["align"] = copy.deepcopy(stage)
        p.pop("align_backup", None)
        pipeline.mark_stale(p, "align")
        projects.save(p)
        self._capture_undo_point("恢复上一版时轴", "align")
        self.show_step("align")
        self._refresh()
        self.auto_page._refresh_run_state()
        self._note("已恢复自动打轴前的时轴")
        self._toast("已恢复自动打轴前的时轴")

    def _on_align_autosave(self, payload: dict) -> None:
        p = self.project
        if not p:
            return
        artifact = payload.get("artifact")
        if not artifact:
            return
        p["artifacts"]["align"] = artifact
        p["stages"]["align"].update(status="done", at=time.time())
        anchors = payload.get("manual_anchors") or {}
        if anchors:
            # 手动补时轴的行时间随时写回：从左侧导航离开 ④ 也不会丢失锚点。
            p.setdefault("manual_anchors", {}).update(
                {str(k): int(v) for k, v in anchors.items()})
        pipeline.mark_stale(p, "align")
        projects.save(p)
        self._capture_undo_point("编辑时轴", "align")
        stamp = time.strftime("%H:%M:%S")
        self.saved_label.setText(f"已保存 {stamp}")
        self.align_page.set_saved(stamp)
        self.align_page.set_status("done")
        self.steps["align"].set_status("done")
        self.status_left.setText("")

    def _on_align_next(self) -> None:
        if not self.project:
            return
        self.align_page.set_status("done")
        self._note("④ 时轴已保存，进入⑤应用模板")
        self.show_step("sub")

    def _on_sub_done(self, payload: dict) -> None:
        p = self.project
        if not p:
            return
        meta = payload.get("meta") or {}
        if not meta:
            return
        p.setdefault("artifacts", {})["sub"] = meta
        st = p["stages"].setdefault("sub", {"status": "pending", "rev": 0, "at": None})
        st.update(status="done", at=time.time(), rev=int(st.get("rev", 0)) + 1)
        pipeline.mark_stale(p, "sub")
        projects.save(p)
        self._capture_undo_point("应用模板", "sub")
        self._refresh()
        self._note(f"⑤ 模板完成：{meta.get('events', 0)} 条事件 → {meta.get('ass', 'main.ass')}")
        self._toast(f"模板已应用：{meta.get('events', 0)} 条事件")

    def _on_sub_next(self) -> None:
        if not self.project:
            return
        self._note("⑤ 产物已就绪，进入⑥压制导出")
        self.show_step("render")

    def _on_template_edit_line(self, page_index: int, line_index: int) -> None:
        if not self.project:
            return
        self.show_step("align")
        self.align_page.reveal_line(page_index, line_index)

    def _on_template_changed(self, path: str) -> None:
        p = self.project
        if not p:
            return
        p.setdefault("template", {})["path"] = path
        projects.save(p)
        self._note(f"模板切换：{Path(path).name}" if path else "恢复内置模板")

    # ------------------------------------------------------------ ⑥ 压制/分离
    def _on_render_done(self, payload: dict) -> None:
        p = self.project
        if not p:
            return
        meta = payload.get("meta") or {}
        if not meta:
            return
        p.setdefault("artifacts", {})["render"] = meta
        p.setdefault("render", {})["name"] = meta.get("name") or ""
        st = p["stages"].setdefault("render", {"status": "pending", "rev": 0, "at": None})
        st.update(status="done", at=time.time(), rev=int(st.get("rev", 0)) + 1)
        projects.save(p)
        self._refresh()
        size = float(meta.get("total_size", 0)) / 1048576
        self._note(f"⑥ 压制完成：{size:.1f}MB / {meta.get('elapsed_s', '—')}s")
        self._toast(f"压制完成：{size:.1f}MB")

    def _on_sep_progress(self, pct: int, msg: str) -> None:
        if self.project:
            self.status_left.setText(f"伴奏分离中 {pct}%")

    def _on_sep_done(self, meta: dict) -> None:
        self.status_left.setText("")
        self._note(f"伴奏已就绪：{meta.get('instrumental', '')}")
        self._toast("伴奏已就绪")

    def _on_sep_failed(self, err: str) -> None:
        self.status_left.setText("")
        if err != "已取消":
            self._note("伴奏分离失败：" + err)

    def _cancel_job(self, stage: str) -> None:
        if self._job and self._job.isRunning():
            self._job.cancel()
            self._note("已请求取消")

    def _open_work(self) -> None:
        if not self.project:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(projects.workdir(self.project))))

    def _open_settings(self, initial_tab: str = "general") -> None:
        from ui.settings_dialog import SettingsDialog  # noqa: PLC0415

        dlg = SettingsDialog(
            self, initial_tab=initial_tab,
            template_path=str(template_library.active_path(self.project)),
            translation_speed=template_core.translation_speed(self.project),
        )
        if dlg.exec():
            self.edit_page.on_settings_updated()
            self.reading_page.on_settings_updated()
            self.auto_page.on_settings_updated()
            self.align_page.on_settings_updated()
            self.template_page.on_settings_updated()
            self.render_page.on_settings_updated()
            self._note("全局设置已保存")
            self._toast("设置已保存")

    def _open_data(self) -> None:
        storage.DATA.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(storage.DATA)))
        self._toast(f"数据目录：{storage.DATA}")

    def _show_log(self) -> None:
        LogDialog(self, self._log).exec()

    def _reset_project(self) -> None:
        if not self.project:
            return
        if not dialogs.ask_confirm(
                self, "重置项目",
                "清空这个项目的歌词、阶段状态与产物？视频与封面保留。",
                ok_text="确定重置", danger=True):
            return
        p = self.project
        self.reading_page.shutdown()
        self.auto_page.shutdown()
        self.align_page.shutdown(final=False)
        self.template_page.shutdown()
        self.render_page.shutdown()
        work = projects.workdir(p)
        shutil.rmtree(work, ignore_errors=True)
        p["lyrics"]["raw"] = ""
        p["lyrics"]["pages"] = [{"name": "主词", "original": "",
                                 "translation": "", "combined": ""}]
        p["lyrics"]["language_mode"] = "bilingual"
        p.pop("manual_anchors", None)
        p.pop("page_style_groups", None)
        p["stages"] = pipeline.new_project()["stages"]
        p["artifacts"] = {}
        p.pop("align_backup", None)
        projects.save(p)
        default_pages = [{"name": "主词", "original": "",
                          "translation": "", "combined": ""}]
        self.edit_page.set_pages(default_pages)
        self._stop_edit_timers()
        self.edit_page.set_language_mode("bilingual")
        self.reading_page.set_project(p, default_pages, None)
        self.auto_page.set_project(p)
        self.align_page.set_project(p, reload=True)
        self.template_page.set_project(p)
        self.render_page.set_project(p)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._last_project_snap = self._project_snapshot(p)
        self._note("项目已重置")
        self._toast("项目已重置")
        self._refresh()

    # ------------------------------------------------------------ 编辑菜单与全局撤销
    @staticmethod
    def _project_snapshot(project: dict | None) -> dict | None:
        if not isinstance(project, dict):
            return None
        return {
            k: copy.deepcopy(project.get(k))
            for k in (
                "lyrics", "artifacts", "stages", "page_style_groups",
                "singers", "translation", "template_extras", "manual_anchors",
                "align_backup",
            )
            if k in project
        }

    def _current_stage_key(self) -> str:
        idx = self.stack.currentIndex() - 1
        return ORDER[idx] if 0 <= idx < len(ORDER) else ""

    def _capture_undo_point(self, label: str, stage_key: str | None = None) -> None:
        if self._restoring_undo or not self.project:
            return
        cur = self._project_snapshot(self.project)
        if cur is None:
            return
        if self._last_project_snap is None:
            self._last_project_snap = cur
            return
        if cur == self._last_project_snap:
            return
        self._undo_stack.append({
            "stage": stage_key or self._current_stage_key() or "edit",
            "label": label,
            "before": copy.deepcopy(self._last_project_snap),
            "after": copy.deepcopy(cur),
        })
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._last_project_snap = cur

    def _restore_snapshot(self, snap: dict, stage_key: str) -> None:
        if not self.project or not isinstance(snap, dict):
            return
        self._restoring_undo = True
        try:
            for k in (
                "lyrics", "artifacts", "stages", "page_style_groups",
                "singers", "translation", "template_extras", "manual_anchors",
                "align_backup",
            ):
                if k in snap:
                    self.project[k] = copy.deepcopy(snap[k])
                elif k in self.project:
                    self.project.pop(k, None)
            projects.save(self.project)
            pages = _load_pages(self.project)
            self.edit_page.set_pages(pages)
            self._stop_edit_timers()
            self.edit_page.set_language_mode(
                (self.project.get("lyrics") or {}).get("language_mode", "bilingual"))
            self.reading_page.set_project(
                self.project, pages, (self.project.get("artifacts") or {}).get("reading"))
            self.auto_page.set_project(self.project)
            self.align_page.set_project(self.project, reload=True)
            self.template_page.set_project(self.project)
            self.render_page.set_project(self.project)
            target = stage_key if stage_key in ORDER else "edit"
            self.show_step(target)
            self._refresh()
            self._last_project_snap = copy.deepcopy(snap)
        finally:
            self._restoring_undo = False

    def _active_text_editor(self):
        cur_page = self.stack.currentWidget()
        fw = QApplication.focusWidget()
        if isinstance(fw, (QPlainTextEdit, QTextEdit, QLineEdit)) and (
            cur_page is None or cur_page is fw or cur_page.isAncestorOf(fw)
        ):
            return fw
        stage = self._current_stage_key()
        if stage == "edit":
            return self.edit_page.original_editor
        if stage == "reading" and self.reading_page.result_view.isVisible():
            return self.reading_page.result_view
        if stage == "align":
            return self.align_page.line_edit
        return None

    def _edit_undo(self) -> None:
        if not self.project:
            return
        ed = self._active_text_editor()
        if ed is not None and ed.hasFocus() and (
            (isinstance(ed, QLineEdit) and ed.isUndoAvailable())
            or (isinstance(ed, (QPlainTextEdit, QTextEdit)) and ed.document().isUndoAvailable())
        ):
            ed.undo()
            return
        if not self._undo_stack:
            self._toast("没有可撤销的操作")
            return
        entry = self._undo_stack.pop()
        self._redo_stack.append(entry)
        self._restore_snapshot(entry["before"], entry["stage"])
        self._toast(f"已撤销：{entry['label']}")

    def _edit_redo(self) -> None:
        if not self.project:
            return
        ed = self._active_text_editor()
        if ed is not None and ed.hasFocus() and (
            (isinstance(ed, QLineEdit) and ed.isRedoAvailable())
            or (isinstance(ed, (QPlainTextEdit, QTextEdit)) and ed.document().isRedoAvailable())
        ):
            ed.redo()
            return
        if not self._redo_stack:
            self._toast("没有可重做的操作")
            return
        entry = self._redo_stack.pop()
        self._undo_stack.append(entry)
        self._restore_snapshot(entry["after"], entry["stage"])
        self._toast(f"已重做：{entry['label']}")

    def _edit_cut(self) -> None:
        ed = self._active_text_editor()
        if ed is not None and not ed.isReadOnly():
            ed.cut()

    def _edit_copy(self) -> None:
        ed = self._active_text_editor()
        if ed is not None:
            ed.copy()

    def _edit_paste(self) -> None:
        ed = self._active_text_editor()
        if ed is not None and not ed.isReadOnly():
            ed.paste()

    def _open_find_replace(self, *, replace_mode: bool = False) -> None:
        if not self.project:
            return
        ed = self._active_text_editor()
        if ed is None:
            self._toast("当前页面没有可查找的文本框")
            return
        _FindReplaceDialog(self, ed, replace_mode=replace_mode).exec()

    def _open_edit_menu(self) -> None:
        menu = QMenu(self)
        act_undo = menu.addAction("撤销\tCtrl+Z")
        act_redo = menu.addAction("重做\tCtrl+Y")
        menu.addSeparator()
        act_cut = menu.addAction("剪切\tCtrl+X")
        act_copy = menu.addAction("复制\tCtrl+C")
        act_paste = menu.addAction("粘贴\tCtrl+V")
        menu.addSeparator()
        act_find = menu.addAction("查找\tCtrl+F")
        act_replace = menu.addAction("替换\tCtrl+H")

        ed = self._active_text_editor()
        has_ed = ed is not None
        can_write = has_ed and not ed.isReadOnly()
        act_copy.setEnabled(has_ed)
        act_find.setEnabled(has_ed)
        for a in (act_cut, act_paste, act_replace):
            a.setEnabled(can_write)

        act_undo.triggered.connect(self._edit_undo)
        act_redo.triggered.connect(self._edit_redo)
        act_cut.triggered.connect(self._edit_cut)
        act_copy.triggered.connect(self._edit_copy)
        act_paste.triggered.connect(self._edit_paste)
        act_find.triggered.connect(lambda: self._open_find_replace(replace_mode=False))
        act_replace.triggered.connect(lambda: self._open_find_replace(replace_mode=True))

        pos = self.titlebar.btn_edit.mapToGlobal(
            self.titlebar.btn_edit.rect().bottomLeft())
        menu.exec(pos)

    # ------------------------------------------------------------ 窗口
    def toggle_max(self) -> None:
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def changeEvent(self, e):  # noqa: N802
        if e.type() == QEvent.WindowStateChange:
            maxed = self.isMaximized()
            self.outer.setContentsMargins(0, 0, 0, 0) if maxed \
                else self.outer.setContentsMargins(14, 14, 14, 14)
            self.root.setProperty("max", "true" if maxed else "false")
            self.root.style().unpolish(self.root)
            self.root.style().polish(self.root)
        super().changeEvent(e)

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if not getattr(self, "_kara_shown_once", False):
            self._kara_shown_once = True
            from . import anim
            anim.fade_in_window(self, duration_ms=190)

    def closeEvent(self, e):  # noqa: N802
        self._shutdown_all_pages(final=True)
        if self.project:
            self._commit_text()
            self._commit_pages()
        super().closeEvent(e)

    def paintEvent(self, _e):  # noqa: N802
        """自己画窗口投影：不用 QGraphicsEffect，避免切页时只刷新鼠标扫过的控件。"""
        if self.isMaximized():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.root.geometry())
        p.setPen(Qt.NoPen)
        for i in range(10, 0, -1):
            p.setBrush(QColor(18, 26, 42, 4))
            p.drawRoundedRect(r.adjusted(-i, -i + 4, i, i + 4), 22 + i, 22 + i)
        p.end()
