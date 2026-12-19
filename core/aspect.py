"""异形视频 → 16:9 纯黑幕布：纯几何计算 + ffprobe/ffmpeg 适配。

几何函数不访问磁盘，便于单测；`ensure_16x9()` 负责探测与实际转码。
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

ASPECT_W, ASPECT_H = 16, 9
ASPECT_TOLERANCE = 0.01
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class AspectError(RuntimeError):
    """异形视频适配失败（可回退原视频）。"""


class AspectCancelled(AspectError):
    """用户取消了适配。"""


@dataclass(frozen=True)
class CanvasPlan:
    source_w: int
    source_h: int
    display_w: float
    display_h: float
    target_w: int
    target_h: int
    inner_w: int
    inner_h: int
    rotation: int
    needs_adapt: bool
    square_pixels: bool

    @property
    def display_ratio(self) -> float:
        return self.display_w / max(1e-9, self.display_h)

    def as_dict(self) -> dict:
        out = asdict(self)
        out["display_ratio"] = round(self.display_ratio, 6)
        return out


def parse_ratio(raw) -> Fraction | None:
    """解析 ffprobe 的 16:9 / 4:3 比例；无效或 0 返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, Fraction):
        return raw if raw > 0 else None
    text = str(raw).strip()
    if not text or text.lower() in ("n/a", "nan", "none", "unknown"):
        return None
    parts = re.split(r"[:/]", text)
    if len(parts) != 2:
        return None
    try:
        num = Fraction(parts[0].strip())
        den = Fraction(parts[1].strip())
    except (ValueError, ZeroDivisionError):
        return None
    if num <= 0 or den <= 0:
        return None
    return num / den


def normalize_rotation(raw) -> int:
    """归一到 0/90/180/270；无效值视为 0。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(value):
        return 0
    return int(round(value)) % 360


def display_dimensions(width: int, height: int, sar=None, dar=None,
                       rotation=0) -> tuple[float, float]:
    """编码宽高 + SAR/DAR + rotation → 实际显示宽高（可能为小数）。"""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError("width/height must be positive")
    ratio = parse_ratio(sar)
    if ratio is not None:
        dw = float(Fraction(w) * ratio)
        dh = float(h)
    else:
        display_ratio = parse_ratio(dar)
        if display_ratio is not None:
            dh = float(h)
            dw = float(Fraction(h) * display_ratio)
        else:
            dw, dh = float(w), float(h)
    if normalize_rotation(rotation) % 180 == 90:
        dw, dh = dh, dw
    return dw, dh


def _even_round(value: float) -> int:
    """四舍五入后取偶（奇数则进一），最小为 2。"""
    n = int(math.floor(float(value) + 0.5))
    if n % 2:
        n += 1
    return max(2, n)


def plan_canvas(width: int, height: int, sar=None, dar=None, rotation=0,
                tolerance: float = ASPECT_TOLERANCE) -> CanvasPlan:
    """计算最小外接 16:9 偶像素画布（宽屏上下补黑边，窄屏左右补黑边）。

    快速路径要求：显示宽高比在 16:9 容差内，**且**像素为方形。
    非 1:1 SAR 即使 DAR 碰巧是 16:9 也要按显示宽高归一（setsar=1），
    以免下游 PlayRes / 预览 / 压制把编码像素当成显示像素。
    """
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise ValueError("width/height must be positive")
    rot = normalize_rotation(rotation)
    dw, dh = display_dimensions(w, h, sar=sar, dar=dar, rotation=rot)
    aspect = dw / dh
    # 旋转后若为 90/270，方形像素的期望编码宽高已经交换
    exp_w, exp_h = (h, w) if rot % 180 == 90 else (w, h)
    square = abs(dw - exp_w) <= 0.5 and abs(dh - exp_h) <= 0.5
    near_16_9 = abs(aspect - ASPECT_W / ASPECT_H) <= tolerance
    needs_adapt = not (near_16_9 and square)
    if aspect > ASPECT_W / ASPECT_H:
        target_w = _even_round(dw)
        target_h = _even_round(target_w * ASPECT_H / ASPECT_W)
    elif aspect < ASPECT_W / ASPECT_H:
        target_h = _even_round(dh)
        target_w = _even_round(target_h * ASPECT_W / ASPECT_H)
    else:
        target_w = _even_round(dw)
        target_h = _even_round(dh)
    if aspect > ASPECT_W / ASPECT_H:
        inner_w = target_w
        inner_h = _even_round(target_w / aspect)
    elif aspect < ASPECT_W / ASPECT_H:
        inner_h = target_h
        inner_w = _even_round(target_h * aspect)
    else:
        inner_w, inner_h = target_w, target_h
    inner_w = max(2, min(target_w, inner_w))
    inner_h = max(2, min(target_h, inner_h))
    return CanvasPlan(
        source_w=w, source_h=h, display_w=dw, display_h=dh,
        target_w=int(target_w), target_h=int(target_h),
        inner_w=int(inner_w), inner_h=int(inner_h),
        rotation=rot, needs_adapt=needs_adapt, square_pixels=square,
    )


def build_filter(plan: CanvasPlan) -> str:
    """为需适配的输入生成等比缩放 + 方形像素 + 居中黑边滤镜。"""
    if not plan.needs_adapt:
        return ""
    return (f"scale={plan.inner_w}:{plan.inner_h}:flags=lanczos,setsar=1,"
            f"pad={plan.target_w}:{plan.target_h}:(ow-iw)/2:(oh-ih)/2:black")


# ---------------------------------------------------------------- ffprobe
def rotation_from_stream(stream: dict) -> int:
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and "rotation" in side:
            return normalize_rotation(side.get("rotation"))
    tags = stream.get("tags") or {}
    for key, value in tags.items():
        if str(key).lower() == "rotate":
            return normalize_rotation(value)
    return 0


def probe_video(media: str | Path) -> dict:
    """ffprobe 读取编码宽高、SAR/DAR、rotation 与时长。"""
    media = Path(media)
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise AspectError("PATH 里找不到 ffprobe，无法检测视频画布")
    cmd = [ffprobe, "-v", "error", "-select_streams", "v:0",
           "-show_entries",
           ("stream=width,height,sample_aspect_ratio,display_aspect_ratio:"
            "stream_tags=rotate:stream_side_data=rotation:format=duration"),
           "-of", "json", str(media)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=60,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AspectError(f"ffprobe 读取视频失败：{exc}") from None
    if proc.returncode != 0:
        raise AspectError("ffprobe 读取视频失败：不是可识别的视频文件")
    try:
        data = json.loads((proc.stdout or b"{}").decode("utf-8", "replace"))
        streams = [s for s in data.get("streams") or [] if isinstance(s, dict)]
        if not streams:
            raise ValueError("no video stream")
        stream = streams[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        if width <= 0 or height <= 0:
            raise ValueError("bad dimensions")
        duration = float((data.get("format") or {}).get("duration") or 0)
        return {
            "width": width, "height": height,
            "sample_aspect_ratio": str(stream.get("sample_aspect_ratio") or ""),
            "display_aspect_ratio": str(stream.get("display_aspect_ratio") or ""),
            "rotation": rotation_from_stream(stream),
            "duration_s": duration,
        }
    except (ValueError, TypeError, AttributeError) as exc:
        raise AspectError(f"ffprobe 输出解析失败：{exc}") from None


def plan_for_probe(probe: dict, tolerance: float = ASPECT_TOLERANCE) -> CanvasPlan:
    return plan_canvas(
        probe.get("width", 0), probe.get("height", 0),
        sar=probe.get("sample_aspect_ratio"),
        dar=probe.get("display_aspect_ratio"),
        rotation=probe.get("rotation", 0), tolerance=tolerance)


# ---------------------------------------------------------------- ffmpeg
def adapt_command(src: Path, tmp_out: Path, plan: CanvasPlan) -> list[str]:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-sn", "-dn",
        "-vf", build_filter(plan),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-c:a", "copy",
        "-map_metadata", "0",
        "-progress", "pipe:1", "-stats_period", "0.25", "-nostats",
        "-f", "matroska", str(tmp_out),
    ]


def _run_adapt(cmd: list[str], duration_s: float, tmp_out: Path,
               progress=None, cancelled=None, log=None) -> None:
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                creationflags=CREATE_NO_WINDOW)
    except OSError as exc:
        raise AspectError(f"无法启动 ffmpeg：{exc}") from None
    tail = ""
    try:
        for raw in proc.stdout or ():
            line = raw.decode("utf-8", "replace").strip()
            if cancelled is not None and cancelled():
                raise AspectCancelled("已取消异形视频适配")
            if not line:
                continue
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                if progress is not None and duration_s > 0:
                    progress(max(0.0, min(1.0, us / (duration_s * 1000000.0))))
            elif line.startswith("progress=end"):
                if progress is not None:
                    progress(1.0)
            elif "=" not in line:
                tail = line
                if log is not None:
                    log(line)
        rc = proc.wait()
        if cancelled is not None and cancelled():
            raise AspectCancelled("已取消异形视频适配")
        if rc != 0:
            raise AspectError("16:9 画布适配失败：" + (tail or f"ffmpeg 退出码 {rc}"))
    except AspectCancelled:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        try:
            proc.stdout and proc.stdout.close()
        except OSError:
            pass


def ensure_16x9(src: str | Path, *, out_dir: str | Path | None = None,
                progress=None, cancelled=None, log=None) -> dict:
    """检测并在需要时把 src 适配为 16:9 动态分辨率画布。

    返回 {"status": "unchanged"|"adapted", "path": 最终视频路径, "plan": dict}。
    适配输出为同目录 <stem>_16x9.mkv，成功后原子替换；失败抛 AspectError，
    调用方应保留原视频回退。
    """
    src = Path(src)
    if not src.is_file():
        raise AspectError(f"视频文件不存在：{src}")
    probe = probe_video(src)
    plan = plan_for_probe(probe)
    result = {"status": "unchanged", "path": str(src), "plan": plan.as_dict(),
              "probe": probe}
    if not plan.needs_adapt:
        if log is not None:
            log(f"视频画布已是 16:9：{plan.source_w}×{plan.source_h}")
        return result
    if cancelled is not None and cancelled():
        raise AspectCancelled("已取消异形视频适配")
    outdir = Path(out_dir) if out_dir else src.parent
    outdir.mkdir(parents=True, exist_ok=True)
    dst = outdir / f"{src.stem}_16x9.mkv"
    tmp = outdir / (dst.name + ".part")
    if log is not None:
        log(f"异形视频适配：{plan.source_w}×{plan.source_h} → "
            f"{plan.target_w}×{plan.target_h}（居中黑边）")
    if progress is not None:
        progress(0.0)
    try:
        _run_adapt(adapt_command(src, tmp, plan), float(probe.get("duration_s") or 0),
                   tmp, progress=progress, cancelled=cancelled, log=log)
        if not tmp.is_file() or tmp.stat().st_size <= 0:
            raise AspectError("16:9 画布适配未产生输出文件")
        os.replace(tmp, dst)
    except AspectCancelled:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except AspectError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise AspectError(f"16:9 画布适配失败：{exc}") from None
    if progress is not None:
        progress(1.0)
    if log is not None:
        log(f"已适配 16:9 画布：{dst.name}（{plan.target_w}×{plan.target_h}）")
    result.update({"status": "adapted", "path": str(dst),
                   "filter": build_filter(plan)})
    return result