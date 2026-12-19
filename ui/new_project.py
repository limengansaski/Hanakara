"""新建项目对话框：歌名 / 歌手 / 本地、图片一图流或 YouTube。"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QStackedWidget, QVBoxLayout, QWidget,
)

from core import aspect, downloader, oneimage, projects, settings, singers, template
from . import dialogs, theme
from .oneimage import OneImageJob, compose_still, write_cover
from .theme import C
from .widgets import Segmented, button


class NewProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.resize(560, 585)

        self.project: dict | None = None
        self.job: downloader.DownloadJob | OneImageJob | None = None
        self.matched_singer: str | None = None
        self._drag = None
        self._closing = False
        self._oneimage_job: OneImageJob | None = None
        self._oneimage_tmp: Path | None = None
        self._oneimage_image: Path | None = None
        self._oneimage_audio: Path | None = None
        self._oneimage_meta: dict[str, str] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        self.card = QFrame()
        self.card.setObjectName("DialogCard")
        outer.addWidget(self.card)

        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        self._build_head(lay)
        self._build_form(lay)
        self._build_footer(lay)
        self.stack.setCurrentIndex(0)

    # ------------------------------------------------------------ UI
    def _build_head(self, lay: QVBoxLayout) -> None:
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(3)
        title = QLabel("新建项目")
        title.setObjectName("DialogTitle")
        hint = QLabel("文件夹按时间戳命名，真实名字记在 project.json 里。")
        hint.setObjectName("DialogHint")
        col.addWidget(title)
        col.addWidget(hint)
        head.addLayout(col, 1)
        close = button("✕", "Ghost")
        close.setFixedSize(30, 30)
        close.clicked.connect(self._cancel)
        head.addWidget(close, 0, Qt.AlignTop)
        lay.addLayout(head)

    def _field(self, lay: QVBoxLayout, label: str, widget: QWidget) -> None:
        box = QVBoxLayout()
        box.setSpacing(4)
        lab = QLabel(label)
        lab.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        box.addWidget(lab)
        box.addWidget(widget)
        lay.addLayout(box)

    def _build_form(self, lay: QVBoxLayout) -> None:
        self.title_edit = QLineEdit()
        self.artist_edit = QLineEdit()
        self.album_edit = QLineEdit()
        self.album_edit.setPlaceholderText("可选")
        self._field(lay, "歌名", self.title_edit)
        self._field(lay, "歌手", self.artist_edit)
        self._field(lay, "专辑", self.album_edit)

        src_lab = QLabel("素材来源")
        src_lab.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        lay.addWidget(src_lab)
        self.seg = Segmented(["本地视频", "图片一图流", "网络视频"], "本地视频")
        self.seg.changed.connect(self._on_source)
        lay.addWidget(self.seg)

        self.stack = QStackedWidget()
        self.stack.setFixedHeight(142)

        local = QWidget()
        l_lay = QVBoxLayout(local)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("PathEdit")
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText("选择 mp4 / mkv …")
        browse = button("浏览", "Secondary")
        browse.clicked.connect(self._browse)
        row.addWidget(self.path_edit, 1)
        row.addWidget(browse)
        l_lay.addLayout(row)
        tip = QLabel("会自动复制一份到项目文件夹，大文件需要一点时间；进入项目时抽一帧当封面。")
        tip.setObjectName("DialogHint")
        l_lay.addWidget(tip)
        l_lay.addStretch(1)
        self.stack.addWidget(local)

        still = QWidget()
        s_lay = QVBoxLayout(still)
        s_lay.setContentsMargins(0, 0, 0, 0)
        s_lay.setSpacing(6)
        image_row = QHBoxLayout()
        image_row.setSpacing(8)
        self.image_edit = QLineEdit()
        self.image_edit.setObjectName("PathEdit")
        self.image_edit.setReadOnly(True)
        self.image_edit.setPlaceholderText("选择图片 jpg / png / webp …")
        image_btn = button("选择图片", "Secondary")
        image_btn.clicked.connect(self._browse_image)
        image_row.addWidget(self.image_edit, 1)
        image_row.addWidget(image_btn)
        s_lay.addLayout(image_row)
        audio_row = QHBoxLayout()
        audio_row.setSpacing(8)
        self.audio_edit = QLineEdit()
        self.audio_edit.setObjectName("PathEdit")
        self.audio_edit.setReadOnly(True)
        self.audio_edit.setPlaceholderText("选择音频 flac / wav / mp3 …")
        audio_btn = button("选择音频", "Secondary")
        audio_btn.clicked.connect(self._browse_audio)
        audio_row.addWidget(self.audio_edit, 1)
        audio_row.addWidget(audio_btn)
        s_lay.addLayout(audio_row)
        tip3 = QLabel("生成 1920×1080 30fps 一图流源视频，并自动启用音乐播放器模式。")
        tip3.setObjectName("DialogHint")
        tip3.setWordWrap(True)
        s_lay.addWidget(tip3)
        s_lay.addStretch(1)
        self.stack.addWidget(still)

        net = QWidget()
        n_lay = QVBoxLayout(net)
        n_lay.setContentsMargins(0, 0, 0, 0)
        n_lay.setSpacing(6)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://www.youtube.com/watch?v=…")
        n_lay.addWidget(self.url_edit)
        tip2 = QLabel("默认 1080p 上限，NVENC 转码，同时抓最高画质封面。目前只适配 YouTube。")
        tip2.setObjectName("DialogHint")
        tip2.setWordWrap(True)
        n_lay.addWidget(tip2)
        n_lay.addStretch(1)
        self.stack.addWidget(net)

        lay.addWidget(self.stack)

        self.status = QLabel("")
        self.status.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.hide()
        lay.addWidget(self.status)
        lay.addWidget(self.progress)

    def _build_footer(self, lay: QVBoxLayout) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_create = button("创建项目", "Primary")
        row.addWidget(self.btn_cancel)
        row.addWidget(self.btn_create)
        lay.addLayout(row)
        self.btn_cancel.clicked.connect(self._cancel)
        self.btn_create.clicked.connect(self._create)
        self.title_edit.returnPressed.connect(self._create)

    # ------------------------------------------------------------ 逻辑
    def _is_network(self) -> bool:
        return self.stack.currentIndex() == 2

    def _is_image(self) -> bool:
        return self.stack.currentIndex() == 1

    def _on_source(self, value: str) -> None:
        self.stack.setCurrentIndex(
            {"本地视频": 0, "图片一图流": 1, "网络视频": 2}.get(value, 0))
        self.status.setText("")

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频", "",
            "视频/音频 (*.mp4 *.mkv *.webm *.mov *.flv *.ts *.mp3 *.m4a *.wav *.flac *.aac *.ogg);;所有文件 (*)")
        if path:
            self.path_edit.setText(path)

    def _browse_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择图片", "",
            "图片 (*.jpg *.jpeg *.png *.webp *.bmp);;所有文件 (*)")
        if path:
            self.image_edit.setText(path)

    def _browse_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择音频", "",
            "音频 (*.flac *.wav *.mp3 *.m4a *.aac *.ogg *.opus);;所有文件 (*)")
        if path:
            self.audio_edit.setText(path)
            self._autofill_audio_meta(path)

    def _autofill_audio_meta(self, path: str) -> None:
        try:
            info = oneimage.audio_info(Path(path))
        except Exception:  # noqa: BLE001
            return
        for edit, key in ((self.title_edit, "title"),
                          (self.artist_edit, "artist"),
                          (self.album_edit, "album")):
            value = str(info.get(key) or "").strip()
            if value and not edit.text().strip():
                edit.setText(value)

    def _busy(self, busy: bool) -> None:
        for w in (self.title_edit, self.artist_edit, self.album_edit,
                  self.seg, self.stack, self.btn_create):
            w.setEnabled(not busy)
        # 取消按钮在处理期间保持可用：复制/16:9 画布适配/下载都可中途取消。
        self.btn_cancel.setEnabled(True)
        self.progress.setVisible(busy)

    def _apply_singer_match(self, project: dict, *extra: str) -> None:
        if not settings.load().get("auto_match_singer", True):
            return
        title = self.title_edit.text().strip()
        artist = self.artist_edit.text().strip()
        record = singers.match([title, artist, *extra])
        if not record:
            return
        project["theme"] = singers.palette(record)
        project["singers"] = [dict(record)]
        self.matched_singer = record.get("name") or ""
        projects.save(project)

    def _create(self) -> None:
        if self._is_image():
            audio = self.audio_edit.text().strip()
            if audio:
                self._autofill_audio_meta(audio)
        title = self.title_edit.text().strip()
        if not title:
            self.status.setText("先填歌名")
            self.title_edit.setFocus()
            return
        artist = self.artist_edit.text().strip()
        album = self.album_edit.text().strip()

        if self._is_image():
            self._create_one_image(title, artist, album)
            return

        if not self._is_network():
            path = self.path_edit.text().strip()
            if not path or not Path(path).is_file():
                self.status.setText("选择一个存在的视频文件")
                return
            p = projects.create(
                title, artist, {"kind": "local", "path": path, "status": "ready"},
                album=album)
            self._apply_singer_match(p, Path(path).name)
            name = self._copy_local(p, path)
            if self._closing or not name:
                projects.delete(p["id"])
                return
            outdir = projects.project_dir(p)
            cover = downloader.grab_cover(outdir / name, outdir / "cover.jpg")
            if cover:
                p["cover"] = "cover.jpg"
            projects.save(p)
            self.project = p
            self._busy(False)
            self.accept()
            return

        url = self.url_edit.text().strip()
        if not url.lower().startswith(("http://", "https://")):
            self.status.setText("填一个 YouTube 链接")
            return
        base = downloader.find_ytdlp()
        if not base:
            self.status.setText("找不到 yt-dlp：把它放到程序目录或 data/bin 下")
            return
        p = projects.create(
            title, artist, {"kind": "youtube", "url": url, "status": "downloading"},
            album=album)
        self._apply_singer_match(p, url)
        self.project = p
        outdir = projects.project_dir(p)
        job = downloader.DownloadJob(url, outdir, base, self)
        self.job = job
        self._busy(True)
        self.status.setText("准备下载…")

        job.progressed.connect(self._on_download_progress)
        job.succeeded.connect(self._download_ok)
        job.failed.connect(self._download_fail)
        job.finished.connect(lambda j=job: self._clear_job(j))
        job.start()

    def _create_one_image(self, title: str, artist: str, album: str) -> None:
        image_path = Path(self.image_edit.text().strip())
        audio_path = Path(self.audio_edit.text().strip())
        if not image_path.is_file() or not audio_path.is_file():
            self.status.setText("选择图片和音频文件")
            return
        tmp = Path(tempfile.mkdtemp(prefix="hanakara_oneimage_"))
        self._oneimage_tmp = tmp
        self._oneimage_image = image_path
        self._oneimage_audio = audio_path
        self._oneimage_meta = {"title": title, "artist": artist, "album": album}
        self._busy(True)
        self.progress.setValue(0)
        self.status.setText("正在生成一图流背景…")
        QApplication.processEvents()
        try:
            compose_still(image_path, tmp / "still.png")
        except Exception as exc:  # noqa: BLE001
            self._cleanup_oneimage()
            self._busy(False)
            self.status.setText(f"生成一图流背景失败：{exc}")
            return
        self.progress.setValue(2)
        self.status.setText("正在生成一图流视频…")
        job = OneImageJob(tmp / "still.png", audio_path, tmp / "video.mp4", self)
        self.job = job
        self._oneimage_job = job
        job.progressed.connect(self._on_oneimage_progress)
        job.succeeded.connect(self._oneimage_ok)
        job.failed.connect(self._oneimage_fail)
        job.finished.connect(lambda j=job: self._clear_job(j))
        job.start()

    def _on_download_progress(self, value: int, msg: str) -> None:
        if self._closing:
            return
        self.progress.setValue(value)
        self.status.setText(f"{msg} {value}%")

    def _on_oneimage_progress(self, value: int, msg: str) -> None:
        if self._closing:
            return
        self.progress.setValue(value)
        self.status.setText(f"{msg} {value}%")

    def _clear_job(self, job) -> None:
        if self.job is job:
            self.job = None
        if self._oneimage_job is job:
            self._oneimage_job = None

    def _cleanup_oneimage(self) -> None:
        job = self.job
        if isinstance(job, OneImageJob):
            self.job = None
        self._oneimage_job = None
        tmp = self._oneimage_tmp
        self._oneimage_tmp = None
        self._oneimage_image = None
        self._oneimage_audio = None
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    def _enable_music_player(self, project: dict, meta: dict[str, str]) -> None:
        items = template.collect_project_singer_card_items(project)
        actor = str(items[0].get("actor") or "") if items else ""
        extras = project.setdefault("template_extras", {})
        extras["music_player"] = {
            "enabled": True,
            "title": meta.get("title") or "",
            "artist": meta.get("artist") or "",
            "album": meta.get("album") or "",
            "actor": actor,
            "progress": "————————————",
        }

    def _oneimage_ok(self, res: dict) -> None:
        if self._closing:
            return
        meta = dict(self._oneimage_meta)
        image = self._oneimage_image
        audio = self._oneimage_audio
        tmp = self._oneimage_tmp
        video = Path(str(res.get("video") or ""))
        if not image or not audio or not tmp or not video.is_file():
            self._oneimage_fail("生成结果丢失")
            return
        self.status.setText("正在建立项目…")
        QApplication.processEvents()
        project = None
        try:
            source = {"kind": "image", "video": "video.mp4",
                      "image": "cover.jpg", "status": "ready"}
            project = projects.create(
                meta.get("title") or "未命名", meta.get("artist") or "",
                source, album=meta.get("album") or "")
            self._apply_singer_match(project, audio.name)
            outdir = projects.project_dir(project)
            write_cover(image, outdir / "cover.jpg")
            shutil.move(str(video), str(outdir / "video.mp4"))
            project["cover"] = "cover.jpg"
            project["source"]["video"] = "video.mp4"
            project["source"]["status"] = "ready"
            self._enable_music_player(project, meta)
            projects.save(project)
            self.project = project
            self.progress.setValue(100)
            self.status.setText("完成")
            self._cleanup_oneimage()
            self._busy(False)
            self.accept()
        except Exception as exc:  # noqa: BLE001
            if project and project.get("id"):
                projects.delete(project["id"])
            self._cleanup_oneimage()
            self._busy(False)
            self.status.setText(f"建立项目失败：{exc}")

    def _oneimage_fail(self, err: str) -> None:
        if self._closing:
            return
        self._cleanup_oneimage()
        self._busy(False)
        self.status.setText(f"失败：{err}")

    def _copy_progress(self, done: int, total: int) -> None:
        value = int(done * 100 / max(1, total))
        if value != self.progress.value():
            self.progress.setValue(value)
            self.status.setText(f"正在复制视频到项目文件夹… {value}%")
            QApplication.processEvents()

    def _aspect_progress(self, fraction: float) -> None:
        value = int(max(0.0, min(1.0, float(fraction))) * 100)
        self.progress.setValue(value)
        self.status.setText("正在适配 16:9 视频画布（非 16:9 会居中补黑边）… "
                            f"{value}%")
        QApplication.processEvents()

    def _aspect_log(self, text: str) -> None:
        self.status.setText(str(text))
        QApplication.processEvents()

    def _copy_local(self, project: dict, path: str) -> str | None:
        self._busy(True)
        self.progress.setValue(0)
        self.status.setText("正在复制视频到项目文件夹…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        res = None
        try:
            name = projects.copy_media(project, path, self._copy_progress)
            self.status.setText("正在检测视频画布…")
            QApplication.processEvents()
            res = projects.ensure_project_video_aspect(
                project, progress=self._aspect_progress,
                cancelled=lambda: self._closing, log=self._aspect_log)
        except aspect.AspectCancelled:
            self._busy(False)
            self.status.setText("已取消 16:9 视频画布适配")
            return None
        except OSError as exc:  # 磁盘满、权限不足等
            self._busy(False)
            self.status.setText(f"复制视频失败：{exc}")
            return None
        finally:
            QApplication.restoreOverrideCursor()
        if res and res.get("status") == "failed":
            dialogs.show_warning(
                self, "16:9 视频画布适配失败",
                f"{res.get('error') or '未知错误'}\n\n已保留原视频继续创建项目。")
            self.status.setText("16:9 画布适配失败，已回退原视频")
        elif res and res.get("status") == "adapted":
            name = Path(res["path"]).name
            self.status.setText(f"已适配 16:9 画布：{name}")
        self.progress.setValue(100)
        return name

    def _download_ok(self, res: dict) -> None:
        if self._closing:
            return
        p = self.project
        if not p:
            return
        outdir = projects.project_dir(p)
        cover = downloader.to_cover(Path(res["thumb"]) if res.get("thumb") else None, outdir)
        p["source"].update({
            "status": "ready",
            "video": Path(res["video"]).name,
            "cover": cover.name if cover else None,
        })
        if isinstance(res.get("aspect"), dict):
            p["source"]["aspect"] = res["aspect"]
        if res.get("original_video"):
            p["source"].setdefault("original_video", Path(res["original_video"]).name)
        if cover:
            p["cover"] = cover.name
        projects.save(p)
        aspect_state = (res.get("aspect") or {}).get("status")
        if aspect_state == "failed":
            dialogs.show_warning(
                self, "16:9 视频画布适配失败",
                f"{(res.get('aspect') or {}).get('error') or '未知错误'}\n\n"
                "已保留原视频继续创建项目。")
            self.status.setText("16:9 画布适配失败，已回退原视频")
        else:
            self.status.setText("完成")
        self._busy(False)
        self.accept()

    def _download_fail(self, err: str) -> None:
        if self._closing:
            return
        if self.project:
            self.project["source"]["status"] = "failed"
            self.project["source"]["error"] = err
            projects.save(self.project)
        self._busy(False)
        self.status.setText(f"失败：{err}")

    def _cancel(self) -> None:
        if self._closing:
            return
        self._closing = True
        job = self.job
        self.job = None
        self._oneimage_job = None
        if job:
            job.cancel()
            job.wait(4000)
        self._cleanup_oneimage()
        super().reject()

    def reject(self) -> None:
        self._cancel()

    def closeEvent(self, e):  # noqa: N802
        self._closing = True
        job = self.job
        self.job = None
        self._oneimage_job = None
        if job:
            job.cancel()
            job.wait(4000)
        self._cleanup_oneimage()
        super().closeEvent(e)

    # ------------------------------------------------------------ 拖动
    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None
