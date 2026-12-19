"""yt-dlp 下载：1080p 上限 + 最高画质封面 + NVENC 转码。

注意：yt-dlp 路径必须在主线程解析好再传进来。某些受限环境里在线程内调用
shutil.which / os.access 会卡死，真实机器上通常没事，但先解析再传参没有代价，
也顺手避免了重复探测。
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from . import aspect, storage

VIDEO_FORMAT = "bv[height<=1080]+ba/b[height<=1080]"
NVENC = "-c:v h264_nvenc -preset p4 -pix_fmt yuv420p -c:a aac"
X264 = "-c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p -c:a aac"


def find_ytdlp() -> list[str] | None:
    """只在主线程调用。返回可执行的命令前缀，例如 [yt-dlp.exe] 或 [python, -m, yt_dlp]。"""
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    here = storage.program_dir()
    for cand in (here / "yt-dlp.exe", here / "data" / "bin" / "yt-dlp.exe"):
        if cand.is_file():
            return [str(cand)]
    if not getattr(sys, "frozen", False):
        try:
            import yt_dlp  # noqa: F401
            return [sys.executable, "-m", "yt_dlp"]
        except ImportError:
            pass
    return None


class DownloadJob(QThread):
    progressed = Signal(int, str)
    logged = Signal(str)
    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, url: str, outdir: Path, base: list[str], parent=None):
        super().__init__(parent)
        self.url = url.strip()
        self.outdir = outdir
        self.base = base
        self._cancel = False
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._attempt = 0

    def cancel(self) -> None:
        with self._lock:
            self._cancel = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True, timeout=5,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    return
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                proc.terminate()
            except OSError:
                pass

    # ------------------------------------------------------------ 内部
    def _args(self, pp: str) -> list[str]:
        return [
            *self.base[1:],
            "-f", VIDEO_FORMAT,
            "--merge-output-format", "mp4",
            "--postprocessor-args", f"ffmpeg:{pp}",
            "--write-thumbnail",
            "--no-playlist", "--newline", "--no-warnings",
            "-o", "video.%(ext)s",
            "-P", str(self.outdir),
            "--",
            self.url,
        ]

    def _run(self, pp: str) -> int:
        args = self._args(pp)
        self.logged.emit(" ".join(f'"{c}"' if " " in c else c
                                  for c in [self.base[0], *args]))
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with self._lock:
            if self._cancel:
                return -1
            proc = subprocess.Popen(
                [self.base[0], *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=False, creationflags=flags,
            )
            self._proc = proc
        assert proc.stdout is not None

        q: queue.Queue[bytes] = queue.Queue()

        def reader(pipe) -> None:
            try:
                for raw in iter(pipe.readline, b""):
                    q.put(raw)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=reader, args=(proc.stdout,), daemon=True).start()

        while True:
            try:
                raw = q.get(timeout=0.1)
            except queue.Empty:
                raw = b""
            if raw:
                self._line(raw.decode("utf-8", "replace").rstrip("\r\n"))
            # 进程结束就收工：不依赖管道 EOF，孙进程可能仍握着句柄
            if proc.poll() is not None:
                while True:
                    try:
                        raw = q.get_nowait()
                    except queue.Empty:
                        break
                    self._line(raw.decode("utf-8", "replace").rstrip("\r\n"))
                break
        rc = proc.wait()
        try:
            proc.stdout.close()
        except OSError:
            pass
        with self._lock:
            if self._proc is proc:
                self._proc = None
        return rc

    def _line(self, line: str) -> None:
        if line.startswith("[download]") and "%" in line:
            pct = line.split("%", 1)[0].replace("[download]", "").strip()
            try:
                self.progressed.emit(int(float(pct)), "下载中")
            except ValueError:
                pass
        elif line.startswith("[Merger]") or line.startswith("[ffmpeg]"):
            self.progressed.emit(95, "转码中")
            self.logged.emit(line)
        elif "Destination" in line or line.startswith("ERROR") or line.startswith("WARNING"):
            self.logged.emit(line)

    # ------------------------------------------------------------ 执行
    def run(self) -> None:  # noqa: D401
        try:
            low = self.url.lower()
            if not (low.startswith("http://") or low.startswith("https://")):
                self.failed.emit("仅支持 http/https 链接")
                return
            self.outdir.mkdir(parents=True, exist_ok=True)
            self.progressed.emit(0, "解析链接")
            code = self._run(NVENC)
            if self._cancel:
                self.failed.emit("已取消")
                return

            video = self._pick_video()
            if (code != 0 or video is None) and self._attempt == 0:
                self._attempt = 1
                self.logged.emit("首次合并失败或未出成品，清理后用 libx264 重试")
                for f in self.outdir.glob("video.*"):
                    try:
                        f.unlink()
                    except OSError:
                        pass
                code = self._run(X264)
                if self._cancel:
                    self.failed.emit("已取消")
                    return
                video = self._pick_video()

            if code != 0 or video is None:
                self.failed.emit(f"没有拿到完整视频文件，yt-dlp 退出码 {code}")
                return

            self.progressed.emit(96, "检测 16:9 视频画布")
            original_video = video
            aspect_info = None
            try:
                aspect_result = aspect.ensure_16x9(
                    video,
                    progress=lambda frac: self.progressed.emit(
                        96 + int(round(max(0.0, min(1.0, float(frac))) * 4)),
                        "适配 16:9 视频画布"),
                    cancelled=lambda: self._cancel,
                    log=self.logged.emit,
                )
                video = Path(aspect_result["path"])
                aspect_info = {"status": aspect_result["status"],
                               "plan": aspect_result.get("plan")}
            except aspect.AspectCancelled:
                self.failed.emit("已取消")
                return
            except aspect.AspectError as exc:
                self.logged.emit(f"16:9 视频画布适配失败，回退原视频：{exc}")
                aspect_info = {"status": "failed", "error": str(exc)}
            cover = self._pick_thumb()
            self.progressed.emit(100, "完成")
            self.succeeded.emit({
                "video": str(video),
                "thumb": str(cover) if cover else None,
                "size": video.stat().st_size,
                "returncode": code,
                "aspect": aspect_info,
                "original_video": (str(original_video)
                                   if video != original_video else ""),
            })
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))

    def _pick_video(self) -> Path | None:
        files = [
            p for p in self.outdir.glob("video.*")
            if p.suffix.lower() in (".mp4", ".mkv", ".webm")
            and not re.match(r"^video\.f\d+$", p.stem, re.I)
            and p.stat().st_size > 0
        ]
        if not files:
            return None
        files.sort(key=lambda p: p.stat().st_size, reverse=True)
        return files[0]

    def _pick_thumb(self) -> Path | None:
        """只挑文件，不做格式转换；PIL 在线程里不可靠，转换放到主线程。"""
        for pat in ("video.jpg", "video.jpeg", "video.webp", "video.png"):
            p = self.outdir / pat
            if p.is_file() and p.stat().st_size > 0:
                return p
        return None


def to_cover(thumb: Path | None, outdir: Path) -> Path | None:
    """主线程调用：用 ffmpeg 把任意格式封面转成 cover.jpg，不引 Pillow。"""
    if not thumb or not thumb.is_file():
        return None
    target = outdir / "cover.jpg"
    if thumb.suffix.lower() in (".jpg", ".jpeg"):
        if thumb != target:
            thumb.replace(target)
        return target
    ff = shutil.which("ffmpeg")
    if ff:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            subprocess.run([ff, "-y", "-i", str(thumb), "-frames:v", "1",
                            "-q:v", "2", str(target)],
                           capture_output=True, timeout=40, creationflags=flags)
        except Exception:  # noqa: BLE001
            pass
        if target.is_file() and target.stat().st_size > 0:
            thumb.unlink(missing_ok=True)
            return target
    return thumb


def grab_cover(video: Path, out: Path) -> Path | None:
    """本地视频没有封面时，抽第 2 秒的一帧当项目图。"""
    ff = shutil.which("ffmpeg")
    if not ff or not video.is_file():
        return None
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    for ss in ("2", "0"):
        try:
            subprocess.run(
                [ff, "-y", "-ss", ss, "-i", str(video), "-frames:v", "1",
                 "-vf", "scale=1280:-2", str(out)],
                capture_output=True, timeout=40, creationflags=flags,
            )
        except Exception:  # noqa: BLE001
            continue
        if out.is_file() and out.stat().st_size > 0:
            return out
    return None
