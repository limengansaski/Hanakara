"""实时预览视频的编码器探测、并行分片渲染与无重编码拼接。

这个模块是 ui.style_creator 与 core.template_preview 共用的纯后台实现：
不依赖 Qt，可在任意工作线程调用。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import settings

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DEFAULT_PARTS = 4

PREVIEW_ENCODER_ARGS = {
    "cpu": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p"],
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "vbr",
              "-cq", "20", "-b:v", "0", "-pix_fmt", "yuv420p"],
    "amf": ["-c:v", "h264_amf", "-quality", "speed", "-rc", "qvbr",
            "-qvbr_quality_level", "20", "-b:v", "10M",
            "-pix_fmt", "yuv420p"],
}
ENCODER_LABELS = {"nvenc": "NVENC", "amf": "AMD AMF", "cpu": "CPU"}


def preview_encoder() -> str:
    """读取设置中的默认编码器；仅 CPU 设备设置时强制 CPU。"""
    try:
        selected = str(settings.load_render_defaults().get("encoder") or "cpu").strip().lower()
        vendor, _index = settings.parse_gpu_device(settings.load_gpu_device())
    except Exception:  # noqa: BLE001
        return "cpu"
    if vendor == "cpu" or selected not in ("nvenc", "amf"):
        return "cpu"
    return selected


def encoder_args(encoder: str) -> list[str]:
    return list(PREVIEW_ENCODER_ARGS.get(encoder, PREVIEW_ENCODER_ARGS["cpu"]))


def run_preview_encoders(primary: str, attempt, *,
                         cancelled=None, fallback=None) -> bool:
    """先试显卡编码，失败后只回退一次 CPU。"""
    first = primary if primary in ("nvenc", "amf") else "cpu"
    order = [first] if first == "cpu" else [first, "cpu"]
    for encoder in order:
        if cancelled is not None and cancelled():
            return False
        if attempt(encoder):
            return True
        if cancelled is not None and cancelled():
            return False
        if encoder != "cpu" and fallback is not None:
            fallback(encoder)
    return False


def preview_chunks(start_frame: int, n_frames: int,
                   parts: int = DEFAULT_PARTS) -> list[tuple[int, int]]:
    """按帧切分预览渲染任务。"""
    n_frames = max(1, int(n_frames))
    parts = max(1, min(int(parts), n_frames))
    base, extra = divmod(n_frames, parts)
    chunks: list[tuple[int, int]] = []
    cursor = int(start_frame)
    for index in range(parts):
        count = base + (1 if index < extra else 0)
        chunks.append((cursor, count))
        cursor += count
    return chunks


def encode_preview_chunks(
        ff: str, tmp_dir, start_frame: int, n_frames: int,
        video_path, encoder: str, *,
        source_width: int, source_height: int, fps: int,
        filter_for_chunk, background: str = "#181C24",
        parts: int = DEFAULT_PARTS, cancelled=None,
        proc_lock=None, procs: list[subprocess.Popen] | None = None,
        timeout_s: float = 180.0) -> bool:
    """并行渲染各帧分片，再以 concat demuxer 无重编码拼成 MP4。

    filter_for_chunk(chunk_start, chunk_frames) 返回该分片的 ffmpeg -vf，
    其中时间戳必须以 start_frame/fps 为绝对起点（分片内自行 trim）。
    proc_lock/procs 让调用方能在 cancel() 中终止正在运行的 ffmpeg。
    """
    tmp_dir = Path(tmp_dir)
    video_path = Path(video_path)
    chunks = preview_chunks(start_frame, n_frames, parts)
    enc_args = encoder_args(encoder)
    commands: list[list[str]] = []
    for index, (chunk_start, chunk_frames) in enumerate(chunks):
        input_s = (chunk_start + chunk_frames) / fps + 0.15
        commands.append([
            ff, "-y", "-v", "error", "-f", "lavfi", "-i",
            f"color=c={background}:s={int(source_width)}x{int(source_height)}:r={fps}:d={input_s:.3f}",
            "-vf", filter_for_chunk(chunk_start, chunk_frames),
            "-frames:v", str(chunk_frames),
            "-an", "-sn",
            *enc_args,
            f"part_{encoder}_{index}.mp4",
        ])
    started: list[tuple[subprocess.Popen, int]] = []

    def _track(proc: subprocess.Popen) -> None:
        if procs is not None and proc_lock is not None:
            with proc_lock:
                procs.append(proc)

    def _untrack(proc: subprocess.Popen) -> None:
        if procs is not None and proc_lock is not None:
            with proc_lock:
                try:
                    procs.remove(proc)
                except ValueError:
                    pass

    def _cleanup_procs() -> None:
        for proc, _index in started:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            _untrack(proc)

    for index, command in enumerate(commands):
        if cancelled is not None and cancelled():
            _cleanup_procs()
            return False
        proc = subprocess.Popen(
            command, cwd=str(tmp_dir),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW)
        _track(proc)
        started.append((proc, index))
        if cancelled is not None and cancelled():
            _cleanup_procs()
            return False
    errors: list[str] = []
    for proc, index in started:
        try:
            _out, err = proc.communicate(timeout=timeout_s)
            if proc.returncode != 0:
                text = err.decode("utf-8", "replace").strip()
                errors.append(text[-200:] or f"分片 {index} 失败")
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            errors.append(f"分片 {index} 超时")
        finally:
            _untrack(proc)
    if (cancelled is not None and cancelled()) or errors:
        return False
    parts_list = tmp_dir / f"parts_{encoder}.txt"
    parts_list.write_text(
        "\n".join(
            f"file 'part_{encoder}_{index}.mp4'"
            for index in range(len(chunks))),
        encoding="utf-8")
    try:
        res_concat = subprocess.run(
            [ff, "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(parts_list), "-c", "copy", "-movflags", "+faststart",
             str(video_path)],
            cwd=str(tmp_dir), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if cancelled is not None and cancelled():
        return False
    return (res_concat.returncode == 0 and video_path.is_file()
            and video_path.stat().st_size > 0)
