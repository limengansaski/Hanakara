"""③ 自动打轴页面：MiliKara / FA-Kara 双引擎 + 输入检查 + 运行日志 + 结果。

两个引擎都是本地工具，不监听端口，日志直接显示在右侧；引擎选择在左上角
「打轴引擎」标题右侧切换，默认记住上次选择。
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from core import (alignment, assfile, colors, fa_kara, mili, pipeline, projects,
                  separate, settings, singers, template)
from . import dialogs
from .ruby_view import RubyLyricsView
from .theme import C
from .widgets import Card, Chip, Segmented, button


def _stamp(ms) -> str:
    if ms is None:
        return "--:--.--"
    sec, frac = divmod(max(0, int(ms)), 1000)
    minute, sec = divmod(sec, 60)
    return f"{minute:02d}:{sec:02d}.{frac // 10:02d}"


class MiliJob(QThread):
    progressed = Signal(int, str)
    logged = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, project: dict, workdir, runtime, vocals=None,
                 instrumental=None, parent=None):
        super().__init__(parent)
        self.project = project
        self.workdir = workdir
        self.runtime = runtime
        self.vocals = vocals
        self.instrumental = instrumental
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            result = mili.align_project(
                self.project, self.workdir, self.runtime,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                log=self.logged.emit,
                cancelled=lambda: self._cancel,
                vocals=self.vocals, instrumental=self.instrumental)
            self.done.emit(result)
        except mili.Cancelled:
            self.failed.emit("已取消")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class FaKaraJob(QThread):
    progressed = Signal(int, str)
    logged = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, project: dict, workdir, info, vocals=None, parent=None):
        super().__init__(parent)
        self.project = project
        self.workdir = workdir
        self.info = info
        self.vocals = vocals
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            result = fa_kara.align_project(
                self.project, self.workdir, self.info,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                log=self.logged.emit,
                cancelled=lambda: self._cancel,
                vocals=self.vocals)
            self.done.emit(result)
        except fa_kara.Cancelled:
            self.failed.emit("已取消")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class VocalJob(QThread):
    progressed = Signal(int, str)
    logged = Signal(str)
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
            result = separate.ensure(
                self.project,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                log=self.logged.emit,
                cancelled=lambda: self._cancel,
                need_vocals=True)
            self.done.emit(result)
        except separate.Cancelled:
            self.failed.emit("已取消")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class AutoAlignPage(QWidget):
    nextRequested = Signal()
    skipRequested = Signal()
    notified = Signal(str)
    finished = Signal(dict)
    issueActivated = Signal(int, int, int)
    manualRequested = Signal(int, int)
    restoreAlignRequested = Signal()

    def __init__(self):
        super().__init__()
        self.project: dict | None = None
        self.runtime = None
        self.info: dict = {}
        self.fa_runtime = None
        self.fa_python = None
        self.fa_info: dict = {}
        config = settings.load()
        self.engine = str(config.get("align_engine") or "milikara")
        if self.engine not in ("milikara", "fa_kara"):
            self.engine = "milikara"
        self.job: MiliJob | FaKaraJob | None = None
        self.sep_job: VocalJob | None = None
        self._result: dict | None = None
        self._running = False
        self._separating = False
        self._vocals_ready = False
        self._imported = False
        self._issue_rows: list[tuple[int, int]] = []
        self._plan: dict = {}
        self._page_index = 0
        self._page_buttons: list[QPushButton] = []
        self._build()
        self._wire_nav()
        self.redetect()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        columns = QHBoxLayout()
        columns.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(10)
        # 三张卡片按 2:5:3 吃掉多余高度，窗口变大时一起拉高，
        # 不再在结果卡下面留一大块死白；卡片内容仍保持顶部对齐。
        left.addWidget(self._build_engine_card(), 2)
        left.addWidget(self._build_input_card(), 5)
        left.addWidget(self._build_result_card(), 3)
        columns.addLayout(left, 5)
        columns.addWidget(self._build_log_card(), 7)
        root.addLayout(columns, 1)

    def _build_engine_card(self) -> Card:
        card = Card("打轴引擎")

        # 引擎选择放在标题右侧：MiliKara / FA-Kara，使用 Miuix Segmented 滑块。
        self.engine_seg = Segmented(
            ["MiliKara", "FA-Kara"],
            "FA-Kara" if self.engine == "fa_kara" else "MiliKara",
            size="md",
        )
        self.engine_group = self.engine_seg.group
        self.btn_engine_mili, self.btn_engine_fa = self.engine_seg.group.buttons()
        self.engine_seg.changed.connect(
            lambda lbl: self._switch_engine("fa_kara" if lbl == "FA-Kara" else "milikara"))
        card.head.insertWidget(1, self.engine_seg)

        self.chip_engine_state = Chip("检测中…")
        card.head.addWidget(self.chip_engine_state)

        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText("还没有指定引擎目录")
        self.path_edit.setStyleSheet(
            "QLineEdit { background:#F7F8FA; border:none; border-radius:9px;"
            " padding:6px 10px; font-family:Consolas; font-size:11px; color:#5F6673; }")
        card.v.addWidget(self.path_edit)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_pick = button("选择目录", "Secondary")
        self.btn_redetect = button("重新检测", "Ghost")
        self.btn_open = button("打开目录", "Ghost")
        row.addWidget(self.btn_pick)
        row.addWidget(self.btn_redetect)
        row.addStretch(1)
        row.addWidget(self.btn_open)
        card.v.addLayout(row)

        self.engine_hint = QLabel("")
        self.engine_hint.setWordWrap(True)
        self.engine_hint.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        card.v.addWidget(self.engine_hint)

        self.btn_pick.clicked.connect(self._pick_dir)
        self.btn_redetect.clicked.connect(self.redetect)
        self.btn_open.clicked.connect(self._open_dir)
        card.v.addStretch(1)
        return card

    def _build_input_card(self) -> Card:
        card = Card("输入")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        rows = [("源媒体，仅参考", "media"), ("人声", "vocals"),
                ("歌词", "lyrics"), ("对齐方式", "mode")]
        self.values: dict[str, QLabel] = {}
        for row, (name, key) in enumerate(rows):
            label = QLabel(name)
            label.setObjectName("FieldLabel")
            value = QLabel("—")
            value.setStyleSheet("font-size:12px; color:#2A2F3A;")
            value.setWordWrap(True)
            grid.addWidget(label, row, 0)
            grid.addWidget(value, row, 1)
            self.values[key] = value
        grid.setColumnStretch(1, 1)
        card.v.addLayout(grid)

        page_row = QHBoxLayout()
        page_row.setSpacing(8)
        self.page_bar = Segmented(["主词"], "主词", size="md")
        self.page_group = self.page_bar.group
        self.page_bar.changed.connect(self._on_page_tab_selected)
        page_row.addWidget(self.page_bar)
        page_row.addStretch(1)
        self.page_hint = QLabel("")
        self.page_hint.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        page_row.addWidget(self.page_hint)
        card.v.addLayout(page_row)
        self.page_bar.hide()
        # 「手动补时轴」从页签行挪到底部按钮行，与「开始自动打轴」并排；
        # 页签多的时候不再把按钮挤成一小条。
        self.btn_import_vocals = button("导入人声", "Secondary")
        self.btn_import_vocals.setToolTip(
            "导入现成的人声分轨，支持 wav / flac / mp3 / m4a…，不用再剥离")
        self.btn_import_vocals.clicked.connect(self._import_vocals)
        self.btn_manual = button("手动补时轴", "Primary")
        self.btn_manual.setEnabled(False)
        self.btn_manual.clicked.connect(self._manual_timing)
        self.btn_use_verbatim = button("直接采用逐字时轴", "Secondary")
        self.btn_use_verbatim.setToolTip(
            "当前页已携带逐字歌词时轴，直接结合 ② 注音生成 ④ 逐音 \\k 并跳过声学打轴")
        self.btn_use_verbatim.hide()
        self.btn_use_verbatim.clicked.connect(self._use_verbatim_timing)

        sep_row = QHBoxLayout()
        sep_row.setSpacing(8)
        self.btn_separate = button("剥离人声", "Secondary")
        self.btn_sep_cancel = button("取消", "Ghost")
        self.btn_sep_cancel.hide()
        sep_row.addWidget(self.btn_separate)
        sep_row.addWidget(self.btn_sep_cancel)
        sep_row.addStretch(1)
        card.v.addLayout(sep_row)

        self.sep_progress_row = QWidget()
        sep_lay = QHBoxLayout(self.sep_progress_row)
        sep_lay.setContentsMargins(0, 0, 0, 0)
        sep_lay.setSpacing(10)
        self.sep_progress = QProgressBar()
        self.sep_progress.setRange(0, 100)
        self.sep_progress.setValue(0)
        self.sep_progress.setTextVisible(False)
        self.sep_progress.setFixedHeight(8)
        self.sep_msg = QLabel("待剥离")
        self.sep_msg.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.sep_msg.setFixedWidth(110)
        sep_lay.addWidget(self.sep_progress, 1)
        sep_lay.addWidget(self.sep_msg)
        self.sep_progress_row.hide()
        card.v.addWidget(self.sep_progress_row)

        self.input_hint = QLabel("")
        self.input_hint.setWordWrap(True)
        self.input_hint.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        card.v.addWidget(self.input_hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_run = button("开始自动打轴", "Primary")
        self.btn_cancel = button("取消", "Secondary")
        self.btn_cancel.hide()
        row.addStretch(1)
        row.addWidget(self.btn_import_vocals)
        row.addWidget(self.btn_use_verbatim)
        row.addWidget(self.btn_manual)
        row.addWidget(self.btn_run)
        row.addWidget(self.btn_cancel)
        # 卡片拉高时按钮行贴着卡片底部，不悬在中间。
        card.v.addStretch(1)
        card.v.addLayout(row)

        self.run_block_hint = QLabel("")
        self.run_block_hint.setWordWrap(True)
        self.run_block_hint.setStyleSheet(
            "color:#B45309; font-size:11px; padding:2px 2px 0 2px;")
        self.run_block_hint.hide()
        card.v.addWidget(self.run_block_hint)

        self.progress_row = QWidget()
        lay = QHBoxLayout(self.progress_row)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.msg = QLabel("待运行")
        self.msg.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.msg.setFixedWidth(96)
        lay.addWidget(self.progress, 1)
        lay.addWidget(self.msg)
        self.progress_row.hide()
        card.v.addWidget(self.progress_row)

        self.btn_separate.clicked.connect(self._separate_vocals)
        self.btn_sep_cancel.clicked.connect(self._cancel_separation)
        self.btn_run.clicked.connect(self._run)
        self.btn_cancel.clicked.connect(self._cancel)
        return card

    def _build_result_card(self) -> Card:
        card = Card("结果")
        self.chip_engine = Chip("引擎 —")
        self.chip_lines = Chip("0 行")
        self.chip_units = Chip("0 音")
        self.chip_cov = Chip("覆盖率 —")
        self.chip_time = Chip("耗时 —")
        row = QHBoxLayout()
        row.setSpacing(6)
        for chip in (self.chip_lines, self.chip_units, self.chip_cov, self.chip_time):
            row.addWidget(chip)
        row.addStretch(1)
        card.v.addLayout(row)
        card.v.addWidget(self.chip_engine, 0, Qt.AlignLeft)

        self.result_hint = QLabel("还没有结果：点上面的「开始自动打轴」。")
        self.result_hint.setWordWrap(True)
        self.result_hint.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        card.v.addWidget(self.result_hint)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_skip = button("跳过，手动打轴", "Ghost")
        self.btn_next = button("下一步：编辑时轴", "Primary")
        self.btn_next.setEnabled(False)
        self.btn_restore_align = button("恢复上一版时轴", "Secondary")
        self.btn_restore_align.setToolTip("恢复重新自动打轴前的时轴")
        self.btn_restore_align.hide()
        btns.addWidget(self.btn_skip)
        btns.addWidget(self.btn_restore_align)
        btns.addStretch(1)
        btns.addWidget(self.btn_next)
        card.v.addStretch(1)
        card.v.addLayout(btns)
        return card

    def _build_log_card(self) -> Card:
        card = Card()
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addStretch(1)
        self.chip_issue_count = Chip("问题 0")
        head.addWidget(self.chip_issue_count)
        self.issue_align_seg = Segmented(["居左", "居中", "居右"], "居中", size="sm")
        self.issue_align_seg.changed.connect(
            lambda lbl: self.issue_view.set_alignment(
                {"居左": "left", "居中": "center", "居右": "right"}.get(lbl, "center")
            )
        )
        self.issue_align_seg.hide()
        head.addWidget(self.issue_align_seg)
        log_seg = Segmented(["日志", "查看问题音节"], "日志", size="sm")
        self.log_seg = log_seg
        self.log_group = log_seg.group
        self.btn_log_mode, self.btn_issue_mode = log_seg.group.buttons()
        log_seg.changed.connect(
            lambda lbl: self._show_issue_view() if lbl == "查看问题音节" else self._show_log_view())
        self.btn_issue_mode.setEnabled(False)
        # 兼容原来的问题音节按钮引用
        self.btn_issues = self.btn_issue_mode
        head.addWidget(log_seg)
        card.v.addLayout(head)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("Mono")
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText(
            "点「开始自动打轴」后，所选引擎的命令行输出会出现在这里。\n"
            "全程离线，不开端口；FA-Kara 首次可能需要下载模型。")
        self.log_view.setMinimumWidth(360)

        self.issue_summary = QLabel(
            "还没有问题音节。先剥离人声并运行自动打轴。")
        self.issue_summary.setWordWrap(True)
        self.issue_summary.setStyleSheet(
            "color:#8A909C; font-size:11px; padding:2px 2px 6px 2px;")
        self.issue_view = RubyLyricsView(self)
        self.issue_view.set_issue_mode(True)
        self.issue_view.set_show_furigana(True)
        self.issue_view.set_font_size(18)
        self.issue_view.unitActivated.connect(self._on_issue_activated)
        self.issue_scroll = QScrollArea()
        self.issue_scroll.setWidgetResizable(True)
        self.issue_scroll.setFrameShape(QFrame.NoFrame)
        self.issue_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.issue_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.issue_scroll.setStyleSheet(
            "QScrollArea { background:transparent; border:none; }"
            "QScrollBar:vertical { background:transparent; width:8px; margin:2px; }"
            "QScrollBar::handle:vertical { background:#D5DAE3; border-radius:4px; min-height:28px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }")
        self.issue_scroll.setWidget(self.issue_view)
        issue_page = QWidget()
        issue_lay = QVBoxLayout(issue_page)
        issue_lay.setContentsMargins(0, 0, 0, 0)
        issue_lay.setSpacing(4)
        issue_lay.addWidget(self.issue_summary)
        issue_lay.addWidget(self.issue_scroll, 1)

        self.log_stack = QStackedWidget()
        self.log_stack.addWidget(self.log_view)
        self.log_stack.addWidget(issue_page)
        self.log_stack.setCurrentIndex(0)
        card.v.addWidget(self.log_stack, 1)
        return card

    # ------------------------------------------------------------------ 引擎
    def _active_info(self) -> dict:
        return self.fa_info if self.engine == "fa_kara" else self.info

    def _engine_label(self) -> str:
        return "FA-Kara" if self.engine == "fa_kara" else "MiliKara"

    def _sync_engine_buttons(self) -> None:
        self.engine_seg.set_current(self._engine_label())

    def _switch_engine(self, name: str) -> None:
        if name == self.engine:
            return
        if self._running or self._separating:
            self._sync_engine_buttons()
            self.notified.emit("先等当前任务结束，再切换对齐引擎")
            return
        self.engine = name
        config = settings.load()
        config["align_engine"] = name
        settings.save(config)
        self._sync_engine_buttons()
        self.redetect()
        self._refresh_mode_hint()
        self._refresh_input_hint()

    def redetect(self) -> None:
        self.runtime = mili.detect_runtime()
        self.info = mili.runtime_info(self.runtime)
        self.fa_runtime, self.fa_python = fa_kara.detect_runtime()
        self.fa_info = fa_kara.runtime_info(self.fa_runtime, self.fa_python)
        self._refresh_engine_card()
        self._refresh_vocals_state()
        self._refresh_run_state()

    def _refresh_engine_card(self) -> None:
        info = self._active_info()
        ok = bool(info.get("ok"))
        if self.engine == "fa_kara":
            self.chip_engine_state.setText(
                f"就绪 {info.get('python_version') or ''}".strip()
                if ok else "未就绪")
            self.chip_engine_state.set_variant("ok" if ok else "warn")
            python = str(info.get("python") or "")
            self.path_edit.setPlaceholderText(
                "还没有指定 Python；FA-Kara 需要 torch / torchaudio")
            self.path_edit.setText(python)
            self.path_edit.setCursorPosition(0)
            self.path_edit.setToolTip(
                f"FA-Kara 代码：{info.get('path') or '—'}\n"
                f"Python：{python or '—'}\n"
                f"模型：{info.get('model') or '未下载，首次运行自动下载'}")
            self.btn_pick.setText("选择 Python")
            if ok:
                state = "模型已缓存" if info.get("model_ready") else "首次运行下载模型约 1.2GB"
                hint = (f"内置 FA-Kara · MMS_FA；外部 Python "
                        f"{info.get('python_version') or ''}；{state}。"
                        "\nMMS_FA CC-BY-NC 4.0，仅限非商业使用；剥离人声仍需 MiliKara。")
                self.engine_hint.setText(hint)
            else:
                self.engine_hint.setText(
                    f"{info.get('error') or 'FA-Kara 未就绪'}。\n"
                    "需要 Python 3.10+ 且已安装 torch、torchaudio、janome、"
                    "nltk、pyphen、pykakasi、pypinyin、librosa、soundfile；"
                    "点「选择 Python」指到 python.exe。")
        else:
            self.chip_engine_state.setText(
                f"就绪 {info.get('version') or ''}".strip() if ok else "未找到")
            self.chip_engine_state.set_variant("ok" if ok else "warn")
            self.path_edit.setPlaceholderText("还没有指定 MiliKara 文件夹")
            self.path_edit.setText(str(info.get("path") or ""))
            self.path_edit.setCursorPosition(0)
            self.path_edit.setToolTip(str(info.get("path") or ""))
            self.btn_pick.setText("选择目录")
            if ok:
                self.engine_hint.setText(
                    "离线运行，不联网、不开端口；模型 CC-BY-NC-SA-4.0，仅限非商业使用。")
            else:
                self.engine_hint.setText(
                    f"{info.get('error') or '未找到 MiliKara'}。\n"
                    "下载 MiliKara Windows 包解压到任意位置，再点「选择目录」指到该文件夹。")
        self.btn_open.setEnabled(ok and bool(
            info.get("path") or info.get("python")))
        self.btn_pick.setEnabled(not (self._running or self._separating))
        self.btn_redetect.setEnabled(not (self._running or self._separating))

    def _pick_dir(self) -> None:
        if self.engine == "fa_kara":
            start = ""
            current = str(self.fa_info.get("python") or "")
            if current:
                from pathlib import Path
                start = str(Path(current).parent)
            path, _filter = QFileDialog.getOpenFileName(
                self, "选择 FA-Kara 使用的 Python", start,
                "python.exe (python.exe);;所有文件 (*)")
            if not path:
                return
            from pathlib import Path
            probe = fa_kara.probe_python(Path(path))
            if probe is None:
                self.notified.emit("这个文件不是可用的 Python：无法执行")
                return
            missing = probe.get("missing") or []
            if missing:
                self.notified.emit(
                    "这个 Python 缺少 FA-Kara 依赖：" + "、".join(missing))
                return
            config = settings.load()
            config["fa_kara_python"] = path
            settings.save(config)
            self.redetect()
            self.notified.emit("FA-Kara Python 已保存")
            return
        start = self.info.get("path") or ""
        path = QFileDialog.getExistingDirectory(self, "选择 MiliKara 文件夹", start)
        if not path:
            return
        if not mili.detect_runtime(path):
            self.notified.emit("这个文件夹不是 MiliKara 根目录，找不到 python\\python.exe")
            return
        config = settings.load()
        config["milikara_dir"] = path
        settings.save(config)
        self.redetect()
        self.notified.emit("MiliKara 目录已保存")

    def _open_dir(self) -> None:
        info = self._active_info()
        path = str(info.get("path") or info.get("python") or "")
        if path:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ------------------------------------------------------------------ 数据
    def _refresh_vocals_state(self) -> None:
        if not self.project:
            state = {"state": "unavailable", "reason": "没有工程",
                     "path": "", "size": 0}
        else:
            state = separate.vocals_status(self.project)
        self._vocals_ready = state.get("state") == "ready"
        self._imported = bool(state.get("imported"))
        if self._separating:
            self.values["vocals"].setText("剥离中…")
        elif self._vocals_ready and self._imported:
            size = float(state.get("size") or 0) / 1048576.0
            self.values["vocals"].setText(f"导入人声 · {size:.1f}MB")
            self.values["vocals"].setToolTip(
                "导入源：" + (state.get("source") or state.get("path") or ""))
        elif self._vocals_ready:
            size = float(state.get("size") or 0) / 1048576.0
            self.values["vocals"].setText(f"纯人声 · {size:.1f}MB")
            self.values["vocals"].setToolTip(state.get("path") or "")
        elif state.get("state") == "stale":
            self.values["vocals"].setText("需要重新剥离人声")
            self.values["vocals"].setToolTip(state.get("reason") or "")
        else:
            reason = state.get("reason") or "还没有剥离人声"
            self.values["vocals"].setText("未剥离")
            self.values["vocals"].setToolTip(reason)
        if not self._vocals_ready:
            self.values["vocals"].setText(
                "剥离中…" if self._separating else
                ("需要重新剥离" if state.get("state") == "stale" else "未剥离"))
        if self._vocals_ready:
            self.btn_separate.setText("人声已就绪")
        else:
            self.btn_separate.setText(
                "重新剥离人声" if state.get("path") and not self._separating
                else "剥离人声")
        can_sep = (bool(self.project) and not self._running
                   and not self._separating and not self._vocals_ready
                   and bool(state.get("toolchain", {}).get("ok")))
        self.btn_separate.setEnabled(can_sep)
        self.btn_separate.setToolTip(
            state.get("reason") or "用 MiliKara 内置分离模型提取纯人声")
        self.btn_sep_cancel.setVisible(self._separating)
        self._refresh_mode_hint()

    def _rebuild_page_bar(self) -> None:
        pages = self._plan.get("pages") or []
        names = [str(p.get("name") or f"页{i + 1}") for i, p in enumerate(pages)]
        if not names:
            self._page_buttons = []
            self.page_bar.setVisible(False)
            self._update_page_hint()
            return
        self._page_index = max(0, min(self._page_index, len(pages) - 1))
        self.page_bar.set_items(names, names[self._page_index])
        self._page_buttons = list(self.page_bar.group.buttons())
        self.page_bar.setVisible(len(pages) > 1)
        self._update_page_hint()

    def _on_page_tab_selected(self, name: str) -> None:
        pages = self._plan.get("pages") or []
        for index, page in enumerate(pages):
            if str(page.get("name") or f"页{index + 1}") == name:
                self._select_page(index)
                return

    def _select_page(self, index: int) -> None:
        pages = self._plan.get("pages") or []
        if not (0 <= index < len(pages)):
            return
        self._page_index = index
        name = str(pages[index].get("name") or f"页{index + 1}")
        self.page_bar.set_current(name)
        self._update_page_hint()

    def _current_page_verbatim_count(self) -> int:
        if not self.project:
            return 0
        raw_pages = (self.project.get("lyrics") or {}).get("pages") or []
        if 0 <= self._page_index < len(raw_pages):
            return len(raw_pages[self._page_index].get("verbatim") or [])
        return 0

    def _use_verbatim_timing(self) -> None:
        if not self.project:
            return
        v_cnt = self._current_page_verbatim_count()
        if v_cnt <= 0:
            self.notified.emit("当前页没有可用的逐字歌词时轴")
            return
        art = alignment.build_page_from_verbatim(self.project, self._page_index)
        if not art:
            self.notified.emit("无法从逐字歌词构建时轴")
            return
        pipeline.ensure_stages(self.project)
        stages = self.project["stages"]
        prev_rev = int((stages.get("align") or {}).get("rev") or 0)
        stages["align"] = {
            "status": "done",
            "engine": "verbatim",
            "rev": prev_rev + 1,
            "at": time.time(),
        }
        pipeline.mark_stale(self.project, "align")
        try:
            projects.save(self.project)
        except OSError:
            pass
        self.notified.emit(f"已采用逐字歌词时轴：{v_cnt} 行，跳过声学打轴")
        self.nextRequested.emit()

    def _update_page_hint(self) -> None:
        pages = self._plan.get("pages") or []
        v_cnt = self._current_page_verbatim_count()
        if hasattr(self, "btn_use_verbatim"):
            self.btn_use_verbatim.setVisible(v_cnt > 0)
            self.btn_use_verbatim.setEnabled(
                bool(self.project) and v_cnt > 0 and not self._running)
        if not pages:
            self.page_hint.setText("")
            self.btn_manual.setEnabled(False)
            self._refresh_mode_hint()
            return
        page = pages[max(0, min(self._page_index, len(pages) - 1))]
        lines = int(page.get("lines") or 0)
        anchors = int(page.get("anchors") or 0)
        is_main = self._page_index == 0 or str(page.get("name")) == "主词"
        skipped = [str(x) for x in (self._plan.get("skipped_pages") or [])]
        is_skipped = str(page.get("name") or "") in skipped
        if lines <= 0:
            self.page_hint.setText("空页 · 不可删除")
        elif anchors <= 0:
            self.page_hint.setText(
                f"{lines} 行 · 锚点 0 行" +
                (" · 主词可无锚点" if is_main else " · 缺 LRC"))
        else:
            self.page_hint.setText(f"{lines} 行 · 锚点 {anchors} 行")
        if is_skipped:
            self.page_hint.setText(self.page_hint.text() + " · 本次跳过，缺锚点")
        self.btn_manual.setEnabled(
            bool(self.project) and lines > 0 and not self._running
            and not self._separating)
        self.btn_manual.setToolTip(
            f"跳到 ④ 编辑时轴的行模式，手工补「{page.get('name') or '主词'}」"
            "这一页的行时间；返回后会自动作为 LRC 软锚点")
        self._refresh_mode_hint()

    def _refresh_mode_hint(self) -> None:
        """「对齐方式」的值：按歌词 / 锚点 / 引擎 / 人声 / 注音的组合出提示词。"""
        if not hasattr(self, "values"):
            return
        if not self.project:
            self.values["mode"].setText("—")
            self.values["mode"].setToolTip("")
            return
        info = self._plan or {}
        pages = info.get("pages") or []
        page = pages[max(0, min(self._page_index, len(pages) - 1))] if pages else {}
        lines = int(info.get("lines") or 0)
        mode = str(info.get("mode") or "")
        skipped = [str(x) for x in (info.get("skipped_pages") or [])]
        runnable = [str(x) for x in (info.get("runnable_pages") or [])]
        page_name = str(page.get("name") or "主词")
        label = self._engine_label()
        engine_ok = bool(self._active_info().get("ok"))
        detail = ""
        skip_note = ""
        if skipped:
            skip_note = ("没有 LRC 锚点的页：" + "、".join(skipped)
                         + "。本次先跳过，补锚点后再跑会一起对齐。")

        if self._running:
            text = f"{label} 对齐中 · 纯人声"
            detail = "自动打轴正在运行，右侧日志里有实时进度。"
        elif self._separating:
            text = "正在剥离人声 · 完成后才能对齐"
            detail = "对齐只使用纯人声，先等剥离完成。"
        elif lines <= 0:
            text = "没有可对齐歌词 · 先去 ① 导入"
        elif not engine_ok:
            text = (f"{label} 未就绪 · 先选择"
                    + ("Python" if self.engine == "fa_kara" else "引擎目录"))
            detail = str(self._active_info().get("error") or "")
        elif not runnable:
            text = "没有可对齐的页 · 先补 LRC 锚点"
            detail = str(info.get("block_reason") or skip_note)
        elif mode == "plain":
            text = "主词纯声学对齐，无需锚点"
            detail = ("主词不写 LRC 时间也能直接对纯人声跑声学对齐；"
                      "其它页补锚点后会一起对齐。")
            if skipped:
                text += " · " + "、".join(skipped) + " 暂跳过"
                detail += " " + skip_note
            if self._separating:
                text += " · 人声剥离中…"
            elif not self._vocals_ready:
                text += " · 待剥离人声"
            if not info.get("reading"):
                if self.engine == "fa_kara":
                    text += " · 缺 ② 注音"
                    detail += " FA-Kara 需要 ② 注音结果才能对齐汉字。"
                else:
                    text += " · 用原词"
                    detail += " 还没有 ② 注音结果，④ 里没有注音。"
        elif mode == "lrc":
            text = "LRC 软锚点 + 声学对齐"
            detail = f"各页 LRC 时间作为软锚点，{label} 只对纯人声做声学对齐。"
            if skipped:
                text += " · " + "、".join(skipped) + " 暂跳过"
                detail += " " + skip_note
            if self._separating:
                text += " · 人声剥离中…"
            elif not self._vocals_ready:
                text += " · 待剥离人声"
            elif not info.get("reading"):
                if self.engine == "fa_kara":
                    text += " · 缺 ② 注音"
                    detail += " FA-Kara 需要 ② 注音结果才能对齐汉字。"
                else:
                    text += " · 用原词"
                    detail += " 还没有 ② 注音结果，④ 里没有注音。"
        else:
            text = "没有可对齐歌词"
        if page_name and page_name not in text and not self._running:
            detail = f"当前页：{page_name} · {detail}" if detail else f"当前页：{page_name}"
        v_cnt = self._current_page_verbatim_count()
        if v_cnt > 0 and not self._running:
            text = f"已携带逐字歌词 {v_cnt} 行 · {text}"
            detail = f"可直接点下方「直接采用逐字时轴」跳过声学打轴；{detail}"
        self.values["mode"].setText(text)
        self.values["mode"].setToolTip(detail)


    def _manual_target(self) -> tuple[int, int, int]:
        """手动补时轴的目标：(页索引, 页号, 行号)。

        优先跳到缺 LRC 锚点的页；否则用当前页；行取第一条还没打过轴的。
        """
        pages = self._plan.get("pages") or []
        if not pages:
            return 0, 0, 0
        missing = [str(x) for x in (self._plan.get("missing_anchor_pages") or [])]
        index = max(0, min(self._page_index, len(pages) - 1))
        page = pages[index]
        if missing and str(page.get("name") or "") not in missing:
            for i, cand in enumerate(pages):
                if (str(cand.get("name") or "") in missing
                        and int(cand.get("lines") or 0) > 0):
                    index = i
                    page = cand
                    break
        page_index = int(page.get("page") or index)
        lines = [line for line in mili.lyric_lines(self.project or {})
                 if int(line.get("page", -1)) == page_index]
        line_index = 0
        for i, line in enumerate(lines):
            if line.get("start") is None:
                line_index = i
                break
        return index, page_index, line_index

    def _manual_timing(self) -> None:
        if not (self._plan.get("pages") or []):
            return
        page = self._plan["pages"][max(
            0, min(self._page_index, len(self._plan["pages"]) - 1))]
        index, page_index, line_index = self._manual_target()
        if (index != self._page_index
                and str(page.get("name") or "") not in
                [str(x) for x in (self._plan.get("missing_anchor_pages") or [])]):
            self._select_page(index)
            target_name = self._plan["pages"][index].get("name") or ""
            self.notified.emit(f"先补「{target_name}」页的 LRC 锚点")
        self.manualRequested.emit(page_index, line_index)

    def set_project(self, project: dict | None) -> None:
        self.project = project
        self._result = None
        info = mili.plan(project) if project else {"lines": 0, "anchors": 0,
                                                   "mode": "missing",
                                                   "pages": [], "media": ""}
        self._plan = info
        self._page_index = 0
        self._rebuild_page_bar()
        media = info.get("media") or "—"
        self.values["media"].setText(media)
        self.values["media"].setToolTip(info.get("media_path") or "")
        anchors = int(info.get("anchors") or 0)
        lines = int(info.get("lines") or 0)
        self.values["lyrics"].setText(
            f"{lines} 行 · 带时间戳 {anchors} 行" if lines else "还没有歌词")
        mode = info.get("mode")
        skipped_pages = [str(x) for x in (info.get("skipped_pages") or [])]
        runnable_pages = [str(x) for x in (info.get("runnable_pages") or [])]
        # 「对齐方式」的值由 _refresh_mode_hint() 按状态组合生成。
        self._refresh_vocals_state()
        self._refresh_mode_hint()
        self._refresh_input_hint()
        self._update_page_hint()

        status = (project or {}).get("stages", {}).get("autoalign", {}).get("status")
        meta = ((project or {}).get("artifacts") or {}).get("autoalign") or {}
        if status in ("done", "stale") and meta:
            self._show_result(meta, status)
        else:
            self._clear_result(status)
        self._refresh_run_state()

    def _refresh_input_hint(self) -> None:
        if not hasattr(self, "input_hint"):
            return
        if not self.project:
            self.input_hint.setText("先在 ① 导入歌词、② 注音，再回来自动打轴。")
            return
        info = self._plan or {}
        lines = int(info.get("lines") or 0)
        skipped = [str(x) for x in (info.get("skipped_pages") or [])]
        runnable = [str(x) for x in (info.get("runnable_pages") or [])]
        mode = str(info.get("mode") or "")
        if not lines:
            self.input_hint.setText("先在 ① 导入歌词、② 注音，再回来自动打轴。")
        elif not self._vocals_ready:
            if self.engine == "fa_kara":
                self.input_hint.setText(
                    "先「剥离人声」，由 MiliKara 分离模型完成，或「导入人声」；"
                    "对齐只使用纯人声，原视频音轨不参与。")
            else:
                self.input_hint.setText(
                    "先「剥离人声」或「导入人声」；对齐只使用纯人声，"
                    "原视频音轨不参与。")
        elif skipped:
            self.input_hint.setText(
                "本次先对齐 " + ("、".join(runnable) or "主词")
                + "；" + "、".join(skipped)
                + " 没有 LRC 锚点，先跳过；补锚点后再跑会一起对齐。")
        elif self._imported:
            self.input_hint.setText(
                "已导入人声：对齐只使用这条人声，原视频音轨不参与。")
        elif mode == "plain":
            if self.engine == "fa_kara" and not info.get("reading"):
                self.input_hint.setText(
                    "FA-Kara 需要 ② 注音结果才能对齐汉字；先完成注音，"
                    "或切换到 MiliKara 引擎。")
            else:
                self.input_hint.setText(
                    f"主词允许没有 LRC 时间，{self._engine_label()} 会对纯人声跑自由的声学对齐。")
        elif self.engine == "fa_kara" and not info.get("reading"):
            self.input_hint.setText(
                "FA-Kara 需要 ② 注音结果才能对齐汉字；先完成注音，"
                "或切换到 MiliKara 引擎。")
        elif not info.get("reading"):
            self.input_hint.setText(
                "还没有 ② 注音结果：会直接用原词对齐，④ 里没有注音；建议先完成注音。")
        else:
            self.input_hint.setText(
                f"用 ② 注音结果做歌词，LRC 时间戳做软锚点；"
                f"{self._engine_label()} 只对纯人声跑对齐。")

    def set_status(self, status: str | None) -> None:
        text = {"done": "完成", "running": "运行中", "stale": "上游已变",
                "failed": "失败", "pending": "未开始"}.get(status or "", "未开始")
        self.chip_engine_state.setToolTip(f"阶段状态：{text}")
        if status == "running" and not self._running:
            self._set_running(True)

    def _show_result(self, meta: dict, status: str) -> None:
        self._result = meta
        self.chip_engine.setText(f"引擎 {meta.get('engine') or '—'}")
        self.chip_lines.setText(f"{meta.get('lines', 0)} 行")
        self.chip_units.setText(f"{meta.get('units', 0)} 音")
        self.chip_cov.setText("覆盖率 100%" if meta.get("coverage_full") else "覆盖率 局部")
        self.chip_cov.set_variant("ok" if meta.get("coverage_full") else "warn")
        self.chip_time.setText(f"耗时 {meta.get('elapsed_s', '—')}s")
        self.btn_next.setEnabled(bool(self._result))
        if status == "stale":
            self.chip_cov.setText("上游已变")
            self.result_hint.setText("歌词或注音改过了：这版草稿可能过期，建议重跑。")
        else:
            hint = ("草稿已写入 ④ 编辑时轴；在 ④ 校对并提交后，该阶段才算完成。")
            skipped = [str(x) for x in (meta.get("skipped_pages") or [])]
            if skipped:
                hint = ("本次只对齐了 " + "、".join(
                    str(x) for x in (meta.get("pages_included") or []))
                    + "；" + "、".join(skipped)
                    + " 缺 LRC 锚点已跳过；补锚点后再跑会一起对齐。")
            self.result_hint.setText(hint)
        self._refresh_issue_view(meta)

    def _clear_result(self, status: str | None = None) -> None:
        self._result = None
        self._refresh_issue_view({})
        for chip, text in ((self.chip_engine, "引擎 —"), (self.chip_lines, "0 行"),
                           (self.chip_units, "0 音"), (self.chip_cov, "覆盖率 —"),
                           (self.chip_time, "耗时 —")):
            chip.setText(text)
        self.chip_cov.set_variant("normal")
        self.result_hint.setText("还没有结果：点上面的「开始自动打轴」。")
        self.btn_next.setEnabled(False)

    # ------------------------------------------------------------------ 问题音节
    @staticmethod
    def _style_flag(style, key: str) -> bool:
        value = str((style.values if style is not None else {}).get(key, "0"))
        try:
            return float(value) != 0.0
        except ValueError:
            return value.strip().lower() in ("true", "yes")

    def _apply_issue_style_font(self) -> None:
        if not self.project:
            return
        styles = {style.name: style for style in
                  template.project_styles(self.project)}
        style = styles.get("K1") or next(iter(styles.values()), None)
        furi = styles.get("K1-furigana")
        fontname = str((style.values if style is not None else {}).get(
            "Fontname") or "")
        furi_name = str((furi.values if furi is not None else {}).get(
            "Fontname") or fontname)
        self.issue_view.set_style_fonts(
            fontname, furi_name,
            self._style_flag(style, "Bold"),
            self._style_flag(style, "Italic"),
            self._style_flag(style, "Underline"),
            self._style_flag(style, "StrikeOut"))

    def _refresh_issue_view(self, meta: dict | None = None) -> None:
        meta = meta if meta is not None else (self._result or {})
        issues = [item for item in (meta.get("issues") or [])
                  if isinstance(item, dict)]
        artifact = ((self.project or {}).get("artifacts") or {}).get("align") or {}
        pages = artifact.get("pages") or []
        grouped: dict[tuple[int, int], list[dict]] = {}
        for item in issues:
            try:
                key = (int(item.get("page", -1)), int(item.get("line", -1)))
            except (TypeError, ValueError):
                continue
            pi, li = key
            if 0 <= pi < len(pages) and 0 <= li < len(pages[pi].get("lines") or []):
                grouped.setdefault(key, []).append(item)
        rows: list[dict] = []
        highlights: dict[int, set[int]] = {}
        messages: dict[tuple[int, int], str] = {}
        self._issue_rows = []
        for row_idx, ((pi, li), items) in enumerate(sorted(grouped.items())):
            line = pages[pi]["lines"][li]
            rows.append({"line_index": li, "line_ref": line,
                         "units": line.get("units") or []})
            self._issue_rows.append((pi, li))
            unit_set: set[int] = set()
            for item in items:
                try:
                    unit_idx = int(item.get("unit", -1))
                except (TypeError, ValueError):
                    continue
                if unit_idx < 0:
                    continue
                unit_set.add(unit_idx)
                old = messages.get((row_idx, unit_idx), "")
                msg = str(item.get("message") or item.get("code") or "")
                if msg and msg not in old:
                    messages[(row_idx, unit_idx)] = (
                        old + "\n" if old else "") + msg
            highlights[row_idx] = unit_set
        singers_map = singers.project_singers(self.project) if self.project else []
        color_map = {}
        for rec in singers_map:
            name = str(rec.get("name") or "").strip()
            if name:
                color_map[name] = colors.ass_to_qcolor(
                    rec.get("primary") or "&H00FFFFFF&")
        theme = (self.project or {}).get("theme") or {}
        default_color = colors.ass_to_qcolor(
            theme.get("primary") or "&H6D41DD&")
        if hasattr(self, "issue_view"):
            self._apply_issue_style_font()
            self.issue_view.set_show_furigana(True)
            self.issue_view.set_issue_mode(True)
            self.issue_view.set_model(rows, color_map, default_color)
            self.issue_view.set_issue_highlights(highlights, messages)
            self.issue_view.set_position(1_000_000_000)
        valid_unit_keys: set[tuple[int, int, int]] = set()
        for item in issues:
            try:
                p_idx = int(item.get("page", -1))
                l_idx = int(item.get("line", -1))
                u_idx = int(item.get("unit", -1))
            except (TypeError, ValueError):
                continue
            if u_idx >= 0:
                valid_unit_keys.add((p_idx, l_idx, u_idx))
        issue_units = len(valid_unit_keys)
        self.chip_issue_count.setText(
            f"问题 {len(issues)}" if issues else "问题 0")
        self.chip_issue_count.set_variant("warn" if issues else "ok")
        self.btn_issue_mode.setEnabled(bool(issues))
        if issues:
            self.issue_summary.setText(
                f"共 {len(issues)} 处提示 · {issue_units} 个问题音节；"
                "双击深黄底色的音节跳到 ④ 编辑时轴定位。")
        else:
            self.issue_summary.setText("本次自动打轴没有需要复核的问题音节。")
            if self.btn_issue_mode.isChecked():
                self._show_log_view()
        if hasattr(self, "issue_scroll"):
            self.issue_scroll.verticalScrollBar().setValue(0)

    def _show_log_view(self) -> None:
        self.log_seg.set_current("日志")
        self.issue_align_seg.hide()
        self.log_stack.setCurrentIndex(0)

    def _show_issue_view(self) -> None:
        if not self.btn_issue_mode.isEnabled():
            self.log_seg.set_current("日志")
            self.issue_align_seg.hide()
            self.log_stack.setCurrentIndex(0)
            return
        self.log_seg.set_current("查看问题音节")
        self.issue_align_seg.show()
        self.log_stack.setCurrentIndex(1)

    def _on_issue_activated(self, row: int, unit: int) -> None:
        if not (0 <= row < len(self._issue_rows)):
            return
        page, line = self._issue_rows[row]
        self.issueActivated.emit(int(page), int(line), int(unit))

    # ------------------------------------------------------------------ 运行
    def _run_block_reason(self) -> tuple[bool, str]:
        """返回 (能否开始, 不能开始时的原因文案)。"""
        if not self.project:
            return False, "还没有打开工程"
        if self._running:
            return False, "正在自动打轴，等本次跑完"
        if self._separating:
            return False, "正在剥离人声，完成后才能对齐"
        info = self._active_info()
        if not info.get("ok"):
            if self.engine == "fa_kara":
                return False, ("FA-Kara 引擎未就绪：先在左上角选择可用的 "
                               "Python，需安装 torch / torchaudio")
            return False, "MiliKara 引擎未就绪：先在左上角选择引擎目录"
        if not self._vocals_ready:
            return False, "人声未就绪：先「剥离人声」或「导入人声」"
        plan_info = self._plan or {}
        lines = int(plan_info.get("lines") or 0)
        if lines <= 0:
            return False, "没有可对齐的歌词：先去 ① 导入歌词"
        if self.engine == "fa_kara" and not plan_info.get("reading"):
            return False, "FA-Kara 需要 ② 注音结果：先完成注音再对齐"
        if not plan_info.get("can_run", True):
            return False, (str(plan_info.get("block_reason") or "")
                           or "没有可对齐的页：先给对唱页补 LRC 锚点")
        return True, ""

    def _refresh_run_state(self) -> None:
        can_run, block = self._run_block_reason()
        self.btn_run.setEnabled(bool(can_run))
        self.btn_run.setToolTip(
            f"对纯人声运行 {self._engine_label()} 自动打轴" if can_run else block)
        busy = self._running or self._separating
        self.btn_engine_mili.setEnabled(not busy)
        self.btn_engine_fa.setEnabled(not busy)
        self.btn_pick.setEnabled(not busy)
        self.btn_redetect.setEnabled(not busy)
        if hasattr(self, "run_block_hint"):
            self.run_block_hint.setText(block)
            self.run_block_hint.setVisible(bool(block) and not can_run)
        self.btn_skip.setEnabled(
            bool(self.project) and not self._running and not self._separating)
        if hasattr(self, "btn_import_vocals"):
            self.btn_import_vocals.setEnabled(
                bool(self.project) and not self._running
                and not self._separating)
        if hasattr(self, "btn_manual"):
            self._update_page_hint()
        if hasattr(self, "btn_restore_align"):
            has_backup = bool((self.project or {}).get("align_backup"))
            self.btn_restore_align.setVisible(has_backup)
            self.btn_restore_align.setEnabled(has_backup and not busy)

    def _import_vocals(self) -> None:
        """导入现成的人声分轨：转成 vocals.flac，后续直接对齐。"""
        if not self.project or self._separating or self._running:
            return
        start = ""
        imported = separate.imported_vocals(self.project)
        if imported:
            from pathlib import Path
            source = str((imported.get("source") or {}).get("path") or "")
            start = str(Path(source).parent) if source else ""
        path, _filter = QFileDialog.getOpenFileName(
            self, "导入人声", start,
            "音频 (*.wav *.flac *.mp3 *.m4a *.aac *.ogg *.opus);;所有文件 (*)")
        if not path:
            return
        self.log_view.clear()
        workdir = projects.workdir(self.project)
        self._log_workdir = str(workdir)
        self._log_runtime = ""
        self._log_runtime_label = ""
        self._append_log(f"{time.strftime('%H:%M:%S')} 导入人声 · {path}")
        self.notified.emit("正在导入人声…")
        try:
            meta = separate.import_vocals(self.project, path)
        except Exception as exc:  # noqa: BLE001
            self._append_log(f"{time.strftime('%H:%M:%S')} 导入人声失败：{exc}")
            dialogs.show_warning(self, "导入人声失败", str(exc))
            return
        self._refresh_vocals_state()
        self._refresh_run_state()
        size = float(meta.get("size") or 0) / 1048576.0
        name = (meta.get("source") or {}).get("name") or "人声"
        self._append_log(f"{time.strftime('%H:%M:%S')} 导入完成：{name} · {size:.1f}MB")
        self.input_hint.setText(
            "人声已导入：对齐只使用这条人声，原视频音轨不参与。")
        self.notified.emit("人声已导入")

    def _separate_vocals(self) -> None:
        if not self.project or self._separating or self._running:
            return
        state = separate.vocals_status(self.project)
        if state.get("state") == "ready":
            self.notified.emit("人声已经剥离，无需重复处理")
            return
        if not state.get("toolchain", {}).get("ok"):
            self.notified.emit(state.get("reason") or "分离引擎不可用")
            return
        self.log_view.clear()
        workdir = projects.workdir(self.project)
        self._log_workdir = str(workdir)
        self._log_runtime = str(self.runtime or "")
        self._log_runtime_label = "MiliKara"
        self._append_log(f"{time.strftime('%H:%M:%S')} 开始剥离人声 · "
                         "MelBand RoFormer")
        self._separating = True
        self.sep_progress_row.show()
        self.sep_progress.setValue(0)
        self.sep_msg.setText("准备…")
        self._show_log_view()
        self._refresh_vocals_state()
        self._refresh_run_state()
        pid = (self.project or {}).get("id")
        job = VocalJob(self.project, self)
        self.sep_job = job
        job.progressed.connect(lambda pct, msg, j=job, p=pid: self._on_sep_progress(pct, msg, j, p))
        job.logged.connect(lambda line, j=job, p=pid: self._append_log(line) if (j is self.sep_job and p == (self.project or {}).get("id")) else None)
        job.done.connect(lambda meta, j=job, p=pid: self._on_sep_done(meta, j, p))
        job.failed.connect(lambda err, j=job, p=pid: self._on_sep_failed(err, j, p))
        job.finished.connect(lambda j=job: self._clear_sep_job(j))
        job.start()

    def _cancel_separation(self) -> None:
        if self.sep_job is not None and self.sep_job.isRunning():
            self.sep_job.cancel()
            self.sep_msg.setText("取消中…")
            self._append_log("已请求取消人声剥离")

    def _on_sep_progress(self, pct: int, msg: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.sep_job or pid != (self.project or {}).get("id")):
            return
        self.sep_progress.setValue(max(0, min(100, pct)))
        self.sep_msg.setText(msg[:16])

    def _on_sep_done(self, meta: dict, job=None, pid=None) -> None:
        if job is not None and (job is not self.sep_job or pid != (self.project or {}).get("id")):
            return
        self._separating = False
        self.sep_progress.setValue(100)
        self.sep_msg.setText("完成")
        self.sep_progress_row.hide()
        self._refresh_vocals_state()
        self._refresh_run_state()
        self._append_log(f"{time.strftime('%H:%M:%S')} 人声已就绪")
        skipped = [str(x) for x in (self._plan.get("skipped_pages") or [])]
        runnable = [str(x) for x in (self._plan.get("runnable_pages") or [])]
        if skipped:
            self.input_hint.setText(
                "人声已就绪：本次先对齐 " + ("、".join(runnable) or "主词")
                + "；" + "、".join(skipped)
                + " 没有 LRC 锚点，先跳过；补锚点后再跑会一起对齐。")
        else:
            self.input_hint.setText(
                f"人声已就绪：{self._engine_label()} 只对纯人声做对齐。")
        self.notified.emit("人声剥离完成")

    def _on_sep_failed(self, err: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.sep_job or pid != (self.project or {}).get("id")):
            return
        self._separating = False
        self.sep_progress_row.hide()
        self.sep_msg.setText("取消" if err == "已取消" else "失败")
        self._refresh_vocals_state()
        self._refresh_run_state()
        self._append_log(f"{time.strftime('%H:%M:%S')} "
                         f"{'已取消人声剥离' if err == '已取消' else '人声剥离失败：' + err}")
        if err != "已取消":
            self.notified.emit(f"人声剥离失败：{err}")

    def _clear_sep_job(self, job=None) -> None:
        if job is not None and job is not self.sep_job:
            job.deleteLater()
            return
        if self.sep_job is not None:
            self.sep_job.deleteLater()
            self.sep_job = None

    def _run(self) -> None:
        if not self.project or self._running or self._separating:
            return
        engine_info = self._active_info()
        if not engine_info.get("ok"):
            if self.engine == "fa_kara":
                self.notified.emit("先选择 FA-Kara 使用的 Python")
            else:
                self.notified.emit("先选择 MiliKara 目录")
            return
        info = mili.plan(self.project)
        self._plan = info
        if not info.get("lines"):
            self.notified.emit("没有歌词，先完成 ① 导入歌词")
            return
        if self.engine == "fa_kara" and not info.get("reading"):
            self.notified.emit("FA-Kara 需要 ② 注音结果：先完成注音")
            return
        if not info.get("can_run", True):
            self.notified.emit(str(info.get("block_reason")
                                   or "没有可对齐的页：先补 LRC 锚点"))
            self._refresh_run_state()
            return
        skipped = list(info.get("skipped_pages") or [])
        if skipped:
            self.notified.emit(
                "本次先不对齐 " + "、".join(skipped)
                + "：没有 LRC 锚点；补锚点后再跑会一起对齐")
        if not self._vocals_ready:
            self.notified.emit("先「剥离人声」或「导入人声」：对齐只使用纯人声")
            self.input_hint.setText(
                "先「剥离人声」或「导入人声」；对齐不会使用原视频音轨。")
            return
        vocals = separate.vocals_path(self.project)
        instrumental = separate.instrumental_path(self.project)
        imported = separate.imported_vocals(self.project)
        if not vocals.is_file() or (not imported and not instrumental.is_file()):
            self._refresh_vocals_state()
            self.notified.emit("人声分轨不完整，请重新剥离或导入人声")
            return
        if (self.project.get("stages", {}).get("align", {}).get("status") == "done"):
            msg = ("④ 编辑时轴已有校对过的结果。\n"
                   "重新自动打轴会生成新草稿替换当前时轴。")
            if self.project.get("manual_anchors"):
                msg += "\n你手动补时轴保存的时间会作为 LRC 软锚点继续参与对齐。"
            msg += "\n当前时轴会先备份，可在结果卡「恢复上一版时轴」找回。\n继续吗？"
            if not dialogs.ask_confirm(
                    self, "重新自动打轴", msg, ok_text="继续打轴"):
                return
        self._show_log_view()
        self.log_view.clear()
        workdir = projects.workdir(self.project)
        self._log_workdir = str(workdir)
        self._log_runtime = str(self.runtime or "")
        self._log_runtime_label = "MiliKara"
        self._append_log(f"{time.strftime('%H:%M:%S')} 开始自动打轴 · "
                         f"{info.get('lines')} 行 · {info.get('mode')} · 纯人声")
        if imported:
            self._append_log(f"对齐引擎：{self._engine_label()}；"
                             f"输入：导入人声 {vocals.name}")
        else:
            self._append_log(f"对齐引擎：{self._engine_label()}；"
                             f"输入：{vocals.name}；原曲只用于分轨校验")
        if self.engine == "fa_kara":
            self._log_runtime = str(self.fa_python or self.fa_info.get("path") or "")
            self._log_runtime_label = "FA-Kara"
        self._set_running(True)
        self.progress_row.show()
        self.progress.setValue(0)
        self.msg.setText("准备…")
        if self.engine == "fa_kara":
            job = FaKaraJob(self.project, workdir, self.fa_info,
                            vocals=vocals, parent=self)
        else:
            job = MiliJob(self.project, workdir, self.runtime,
                          vocals=vocals,
                          instrumental=None if imported else instrumental,
                          parent=self)
        pid = (self.project or {}).get("id")
        self.job = job
        job.progressed.connect(lambda pct, msg, j=job, p=pid: self._on_progress(pct, msg, j, p))
        job.logged.connect(lambda line, j=job, p=pid: self._append_log(line) if (j is self.job and p == (self.project or {}).get("id")) else None)
        job.done.connect(lambda res, j=job, p=pid: self._on_done(res, j, p))
        job.failed.connect(lambda err, j=job, p=pid: self._on_failed(err, j, p))
        job.finished.connect(lambda j=job: self._clear_job(j))
        job.start()

    def _cancel(self) -> None:
        if self.job is not None and self.job.isRunning():
            self.job.cancel()
            self.msg.setText("取消中…")
            self._append_log("已请求取消")

    def _clear_job(self, job=None) -> None:
        if job is not None and job is not self.job:
            job.deleteLater()
            return
        if self.job is not None:
            self.job.deleteLater()
            self.job = None

    def shutdown(self) -> None:
        for attr in ("sep_job", "job"):
            job = getattr(self, attr, None)
            setattr(self, attr, None)
            if job is None:
                continue
            for sig in ("progressed", "logged", "done", "failed", "finished"):
                s = getattr(job, sig, None)
                if s is not None:
                    try:
                        s.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            if job.isRunning():
                job.cancel()
                job.wait(4000)
            if not job.isRunning():
                job.deleteLater()
        self._running = False
        self._separating = False

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.btn_cancel.setVisible(running)
        self.btn_next.setEnabled(not running and not self._separating
                                 and bool(self._result))
        self.btn_skip.setEnabled(not running and not self._separating)
        self._refresh_vocals_state()
        self._refresh_run_state()

    def _on_progress(self, pct: int, msg: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        self.progress.setValue(max(0, min(100, pct)))
        self.msg.setText(msg[:14])

    def _append_log(self, line: str) -> None:
        text = line
        work = getattr(self, "_log_workdir", "")
        runtime = getattr(self, "_log_runtime", "")
        label = getattr(self, "_log_runtime_label", "MiliKara")
        if work:
            text = text.replace(str(work), "…")
        if runtime:
            text = text.replace(str(runtime), label)
        self.log_view.appendPlainText(text)
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_done(self, result: dict, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        meta = result.get("meta") or {}
        if result.get("artifact") and self.project is not None:
            # finished 信号会给主窗口保存；这里先放进工程，问题音节视图
            # 才能在 _show_result 里立刻拿到新的 unit 坐标。
            self.project.setdefault("artifacts", {})["align"] = result["artifact"]
            self.project.setdefault("stages", {}).setdefault(
                "align", {"status": "draft", "rev": 0, "at": None})
        self._set_running(False)
        self.progress.setValue(100)
        self.msg.setText("完成")
        self._append_log(f"{time.strftime('%H:%M:%S')} 完成：{meta.get('lines')} 行 / "
                         f"{meta.get('units')} 音 · {meta.get('elapsed_s')}s")
        self._show_result(meta, "done")
        self.finished.emit(result)
        self.notified.emit(f"自动打轴完成：{meta.get('lines')} 行 / {meta.get('units')} 音")

    def _on_failed(self, err: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        self._set_running(False)
        self.msg.setText("已取消" if err == "已取消" else "失败")
        self._append_log(f"{time.strftime('%H:%M:%S')} "
                         f"{'已取消' if err == '已取消' else '失败：' + err}")
        if err != "已取消":
            self.notified.emit(f"自动打轴失败：{err}")

    # ------------------------------------------------------------------ 导航
    def next_clicked(self) -> None:
        self.nextRequested.emit()

    def skip_clicked(self) -> None:
        """跳过自动打轴 → 直接进④行模式手动补时轴，时间作为 LRC 锚点保存。"""
        if not (self._plan.get("pages") or []):
            self.skipRequested.emit()
            return
        index, page_index, line_index = self._manual_target()
        self._select_page(index)
        self.manualRequested.emit(page_index, line_index)

    def on_settings_updated(self) -> None:
        self.issue_view.set_furigana_offset(
            int(settings.load_template_defaults().get("furigana_offset", 18)))

    def _request_restore_align(self) -> None:
        self.restoreAlignRequested.emit()

    def _wire_nav(self) -> None:
        self.btn_next.clicked.connect(self.next_clicked)
        self.btn_skip.clicked.connect(self.skip_clicked)
        self.btn_restore_align.clicked.connect(self._request_restore_align)
