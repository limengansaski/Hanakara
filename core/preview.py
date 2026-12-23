"""⑤ 实时渲染预览：ASS 时间窗切片 + ffmpeg 流式出帧。

模板展开后的 main.ass 有约 2.4 万条事件、4MB，libass 每次初始化都要整份解析，
实测约 280ms，每次跳转接近 0.45s。这里按时间切片，只把结束时间晚于目标时刻的
事件写成小 ASS，几十到几百 KB，跳转降到约 0.25s。

视频定位用 `-copyts -ss T`，输入侧快速定位并保留原时间戳。不加 -copyts 时
ffmpeg 会把定位点时间戳归零，ASS 整体偏移；加了之后与从头解码再丢帧的结果
逐像素一致。

输出固定 960×540 / 30fps / BGRA rawvideo，交给 Qt 直接用，不落盘。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import assfile, settings

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

PREVIEW_W = 960
PREVIEW_H = 540
PREVIEW_FPS = 30
FRAME_BYTES = PREVIEW_W * PREVIEW_H * 4

PREVIEW_DIR = "preview"
STILL_ASS = "still.ass"
TAIL_ASS = "tail.ass"

# 预览代理：把原片转成 960×540/30fps、关键帧密集的 H.264，
# 定位时最多只需要解码 0.5s 画面，跳转从 0.3~1s 降到 ~0.15s。
PROXY_NAME = "proxy.mp4"
PROXY_META = "proxy.json"
PROXY_VERSION = 1
PROXY_GOP = 30
PROXY_CRF = 27

_VF_SCALE = (f"scale={PREVIEW_W}:{PREVIEW_H}:force_original_aspect_ratio=decrease,"
             f"pad={PREVIEW_W}:{PREVIEW_H}:(ow-iw)/2:(oh-ih)/2")


class PreviewError(RuntimeError):
    """实时预览的可读错误。"""


# ---------------------------------------------------------------- ffmpeg
def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def available() -> tuple[bool, str]:
    exe = ffmpeg_path()
    if exe:
        return True, exe
    return False, "PATH 里找不到 ffmpeg，实时渲染不可用"


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def err_tail(raw: bytes) -> str:
    lines = [ln for ln in _decode(raw or b"").strip().splitlines() if ln.strip()]
    return lines[-1].strip() if lines else "未知错误"


_err_tail = err_tail  # 兼容旧调用


# ---------------------------------------------------------------- ASS 索引
def _parse_ts(text: str) -> int:
    text = text.strip()
    parts = text.split(":")
    if len(parts) != 3:
        raise ValueError(f"bad ASS timestamp: {text!r}")
    h, m, rest = parts
    return int(round((int(h) * 3600 + int(m) * 60 + float(rest)) * 1000))


class AssIndex:
    """main.ass 的轻量索引：文件头 + 每条 Dialogue 的时间/原文。"""

    def __init__(self, path: Path, prefix: str, events: list[tuple[int, int, str]]):
        self.path = Path(path)
        self.prefix = prefix
        self.events = events
        self.max_end = max((e[1] for e in events), default=0)

    @classmethod
    def load(cls, path: Path) -> "AssIndex":
        path = Path(path)
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        lines = text.splitlines()
        try:
            events_at = next(i for i, ln in enumerate(lines)
                             if ln.strip().lower() == "[events]")
        except StopIteration:
            raise PreviewError(f"{path.name} 里没有 [Events] 段") from None
        fmt = next((i for i in range(events_at + 1, len(lines))
                    if lines[i].startswith("Format:")), None)
        if fmt is None:
            raise PreviewError(f"{path.name} 的 [Events] 段没有 Format 行")
        prefix = "\n".join(lines[:fmt + 1]) + "\n"
        events = []
        for line in lines[fmt + 1:]:
            if not line.startswith("Dialogue:"):
                continue
            fields = line[len("Dialogue:"):].lstrip().split(",", 9)
            if len(fields) < 10:
                continue
            try:
                start = _parse_ts(fields[1])
                end = _parse_ts(fields[2])
            except ValueError:
                continue
            events.append((start, end, line))
        if not events:
            raise PreviewError(f"{path.name} 里没有可用的 Dialogue 行")
        events.sort(key=lambda e: (e[0], e[1]))
        return cls(path, prefix, events)

    def count(self, from_ms: int, until_ms: int | None = None) -> int:
        return sum(1 for st, en, _ in self.events
                   if en >= from_ms and (until_ms is None or st <= until_ms))

    def write_slice(self, out: Path, from_ms: int,
                    until_ms: int | None = None) -> dict:
        """把与 [from_ms, until_ms] 相交的事件写成独立 ASS。

        from_ms 只按「结束时间」过滤：开始得很早、但到 from_ms 还没结束的长事件
        也必须带上，比如整段歌词、演唱者卡；否则画面上会缺东西。
        """
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(out.suffix + ".tmp")
        kept = 0
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(self.prefix)
            for st, en, line in self.events:
                if en < from_ms:
                    continue
                if until_ms is not None and st > until_ms:
                    continue
                f.write(line + "\n")
                kept += 1
        os.replace(tmp, out)
        return {"events": kept, "size": out.stat().st_size, "path": str(out)}


_INDEX_CACHE: dict[str, tuple[int, int, AssIndex]] = {}


def index_for(ass_path: Path) -> AssIndex:
    """缓存解析结果；main.ass 重新生成后 mtime/size 变化会自动重建。"""
    ass_path = Path(ass_path)
    if not ass_path.is_file():
        raise PreviewError(f"还没有 {ass_path.name}，先生成")
    st = ass_path.stat()
    key = str(ass_path.resolve())
    hit = _INDEX_CACHE.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    idx = AssIndex.load(ass_path)
    _INDEX_CACHE[key] = (st.st_mtime_ns, st.st_size, idx)
    return idx


def preview_dir(workdir: Path) -> Path:
    return Path(workdir) / PREVIEW_DIR


def still_ass(workdir: Path, index: AssIndex, at_ms: int) -> Path:
    """静帧用的小切片：目标时刻之后 1s 内开始的事件也带上，防首帧晚一点点。"""
    at_ms = max(0, int(at_ms))
    out = preview_dir(workdir) / STILL_ASS
    index.write_slice(out, at_ms, at_ms + 1000)
    return out


def tail_ass(workdir: Path, index: AssIndex, from_ms: int) -> Path:
    """流式播放用的切片：从目标时刻到结尾的所有事件。"""
    from_ms = max(0, int(from_ms))
    out = preview_dir(workdir) / TAIL_ASS
    index.write_slice(out, from_ms)
    return out


# ---------------------------------------------------------------- 命令
def _sub_path(workdir: Path, path: Path) -> str:
    """ffmpeg 的 subtitles 滤镜路径并转义 libavfilter 保留字符。"""
    try:
        raw = Path(path).resolve().relative_to(Path(workdir).resolve()).as_posix()
    except ValueError:
        raw = Path(path).as_posix()
    return (
        raw.replace("\\", r"\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("[", r"\[")
        .replace("]", r"\]")
        .replace(",", r"\,")
        .replace(";", r"\;")
    )


def _sub_filter(workdir: Path, ass: Path) -> str:
    """构造 ffmpeg subtitles 滤镜；带上 original_size 让 libass 按 PlayRes 正确缩放 \\blur。"""
    res = assfile.read_play_res(ass)
    if res is None:
        res = assfile.read_play_res(Path(workdir) / "main.ass")
    spec = f"subtitles={_sub_path(workdir, ass)}"
    if res is not None:
        spec += f":original_size={res[0]}x{res[1]}"
    return spec


def still_command(media: Path | None, workdir: Path, at_ms: int,
                  ass: Path | None = None) -> list[str]:
    exe = ffmpeg_path()
    if not exe:
        raise PreviewError("找不到 ffmpeg")
    workdir = Path(workdir)
    ass = ass or preview_dir(workdir) / STILL_ASS
    sec = max(0.0, int(at_ms) / 1000.0)
    vf = f"{_VF_SCALE},{_sub_filter(workdir, ass)}"
    if media:
        return [exe, "-v", "error", "-copyts", "-ss", f"{sec:.3f}",
                "-i", str(media), "-an", "-sn", "-frames:v", "1",
                "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgra", "-"]
    # 没有媒体时用黑底，仍能看到字幕/模板效果
    dur = sec + 1.0
    return [exe, "-v", "error", "-f", "lavfi",
            "-i", f"color=c=black:s={PREVIEW_W}x{PREVIEW_H}:r={PREVIEW_FPS}:d={dur:.3f}",
            "-ss", f"{sec:.3f}", "-frames:v", "1",
            "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgra", "-"]


def stream_command(media: Path, workdir: Path, from_ms: int,
                   ass: Path | None = None) -> list[str]:
    exe = ffmpeg_path()
    if not exe:
        raise PreviewError("找不到 ffmpeg")
    workdir = Path(workdir)
    ass = ass or preview_dir(workdir) / TAIL_ASS
    sec = max(0.0, int(from_ms) / 1000.0)
    vf = f"{_VF_SCALE},fps={PREVIEW_FPS},{_sub_filter(workdir, ass)}"
    return [exe, "-v", "error", "-copyts", "-ss", f"{sec:.3f}",
            "-i", str(media), "-an", "-sn",
            "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgra", "-"]


# ---------------------------------------------------------------- 执行
def read_still(media: Path | None, workdir: Path, at_ms: int,
               ass: Path | None = None, timeout: float = 30.0) -> bytes:
    """渲染一帧 BGRA；返回 PREVIEW_W*PREVIEW_H*4 字节。"""
    cmd = still_command(media, workdir, at_ms, ass)
    try:
        proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True,
                              timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise PreviewError("渲染单帧超时") from None
    data = proc.stdout or b""
    if proc.returncode != 0 or len(data) != FRAME_BYTES:
        raise PreviewError("ffmpeg 渲染单帧失败：" + _err_tail(proc.stderr))
    return data


def probe_frame_size() -> tuple[int, int]:
    return PREVIEW_W, PREVIEW_H


# ---------------------------------------------------------------- 媒体探测
_MEDIA_CACHE: dict[str, tuple[int, int, dict]] = {}


def media_info(media: Path | None) -> dict:
    """ffprobe 一次拿到时长与是否有视频轨；带缓存。"""
    if not media:
        return {"duration_ms": 0, "has_video": False}
    media = Path(media)
    try:
        st = media.stat()
    except OSError:
        return {"duration_ms": 0, "has_video": False}
    key = str(media.resolve())
    hit = _MEDIA_CACHE.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return dict(hit[2])
    info = {"duration_ms": 0, "has_video": False}
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries",
                 "format=duration:stream=codec_type", "-of", "default=nw=1",
                 str(media)], capture_output=True, timeout=30,
                creationflags=CREATE_NO_WINDOW)
            if proc.returncode == 0:
                text = proc.stdout.decode("utf-8", "replace")
                duration = 0.0
                for line in text.splitlines():
                    if line.startswith("duration="):
                        try:
                            duration = float(line.split("=", 1)[1])
                        except ValueError:
                            pass
                info = {"duration_ms": int(round(duration * 1000)),
                        "has_video": "codec_type=video" in text}
                _MEDIA_CACHE[key] = (st.st_mtime_ns, st.st_size, info)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return dict(info)


# ---------------------------------------------------------------- 预览代理
def proxy_path(workdir: Path) -> Path:
    return preview_dir(workdir) / PROXY_NAME


def proxy_meta_path(workdir: Path) -> Path:
    return preview_dir(workdir) / PROXY_META


def proxy_ready(workdir: Path, media: Path | None) -> bool:
    """代理存在且仍对应同一份原片。"""
    if not media:
        return False
    media = Path(media)
    proxy = proxy_path(workdir)
    meta_p = proxy_meta_path(workdir)
    try:
        if not proxy.is_file() or proxy.stat().st_size < 65536:
            return False
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return False
        st = media.stat()
    except (OSError, ValueError):
        return False
    try:
        return (int(meta.get("version", 0)) == PROXY_VERSION
                and meta.get("source") == media.name
                and int(meta.get("source_size", -1)) == st.st_size
                and int(meta.get("source_mtime", -1)) == st.st_mtime_ns)
    except (TypeError, ValueError):
        return False


_PROXY_VF = (f"scale={PREVIEW_W}:{PREVIEW_H}:force_original_aspect_ratio=decrease,"
             f"pad={PREVIEW_W}:{PREVIEW_H}:(ow-iw)/2:(oh-ih)/2,"
             f"fps={PREVIEW_FPS},format=yuv420p")

_NVENC = ["-c:v", "h264_nvenc", "-preset", "p1", "-cq", str(PROXY_CRF),
          "-g", str(PROXY_GOP), "-keyint_min", str(PROXY_GOP), "-sc_threshold", "0"]
_AMF = ["-c:v", "h264_amf", "-quality", "speed", "-rc", "qvbr",
        "-qvbr_quality_level", str(PROXY_CRF), "-g", str(PROXY_GOP)]
_X264 = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", str(PROXY_CRF),
         "-g", str(PROXY_GOP), "-keyint_min", str(PROXY_GOP), "-sc_threshold", "0"]


def proxy_candidates() -> list[dict]:
    """按速度排序：NVIDIA CUDA、AMD AMF D3D11、最后纯 CPU。"""
    vendor, idx = settings.parse_gpu_device(settings.load_gpu_device())
    if vendor == "cpu":
        return [{"name": "CPU + x264", "hw": [], "enc": _X264}]
    amd_dx = settings.dxgi_device_index("amd", idx if vendor == "amd" else "0")
    hw_d3d_amd = (["-hwaccel", "d3d11va", "-hwaccel_device", amd_dx]
                  if amd_dx is not None else [])
    if vendor == "amd":
        return [
            {"name": "D3D11 + AMF", "hw": hw_d3d_amd, "enc": _AMF},
            {"name": "D3D11 + x264", "hw": ["-hwaccel", "d3d11va"], "enc": _X264},
            {"name": "CPU + x264", "hw": [], "enc": _X264},
        ]
    hw_cuda = (
        ["-hwaccel", "cuda", "-hwaccel_device", idx]
        if (vendor == "nvidia" and idx.isdigit()) else ["-hwaccel", "cuda"]
    )
    enc_nvenc = [*_NVENC, "-gpu", idx] if (vendor == "nvidia" and idx.isdigit()) else _NVENC
    if vendor == "nvidia":
        return [
            {"name": "CUDA + NVENC", "hw": hw_cuda, "enc": enc_nvenc},
            {"name": "D3D11 + NVENC", "hw": ["-hwaccel", "d3d11va"], "enc": enc_nvenc},
            {"name": "CUDA + x264", "hw": hw_cuda, "enc": _X264},
            {"name": "D3D11 + x264", "hw": ["-hwaccel", "d3d11va"], "enc": _X264},
            {"name": "CPU + x264", "hw": [], "enc": _X264},
        ]
    return [
        {"name": "CUDA + NVENC", "hw": hw_cuda, "enc": enc_nvenc},
        {"name": "D3D11 + NVENC", "hw": ["-hwaccel", "d3d11va"], "enc": enc_nvenc},
        {"name": "D3D11 + AMF", "hw": hw_d3d_amd, "enc": _AMF},
        {"name": "CUDA + x264", "hw": hw_cuda, "enc": _X264},
        {"name": "D3D11 + x264", "hw": ["-hwaccel", "d3d11va"], "enc": _X264},
        {"name": "CPU + x264", "hw": [], "enc": _X264},
    ]


def _proxy_cmd(media: Path, candidate: dict, out: Path) -> list[str]:
    exe = ffmpeg_path()
    if not exe:
        raise PreviewError("找不到 ffmpeg")
    return [exe, "-v", "error", "-y", *candidate["hw"], "-i", str(media),
            "-an", "-sn", "-vf", _PROXY_VF, *candidate["enc"],
            "-progress", "pipe:1", "-nostats", str(out)]


def _probe_candidate(media: Path, candidate: dict) -> bool:
    """用 2 秒样片确认「硬解 + 编码器」这条链路可用。"""
    exe = ffmpeg_path()
    if not exe:
        return False
    cmd = [exe, "-v", "error", "-y", *candidate["hw"], "-t", "2",
           "-i", str(media), "-an", "-sn", "-vf", _PROXY_VF,
           *candidate["enc"], "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


class ProxyCancelled(PreviewError):
    """用户取消生成预览代理。"""


def build_proxy(media: Path, workdir: Path, duration_ms: int = 0,
                progress=None, cancelled=None) -> dict:
    """生成预览代理，同步执行，UI 放到线程里跑。"""
    media = Path(media)
    workdir = Path(workdir)
    progress = progress or (lambda pct, msg: None)
    cancelled = cancelled or (lambda: False)
    if not media.is_file():
        raise PreviewError("找不到原视频，无法生成预览代理")
    out = proxy_path(workdir)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(PROXY_NAME + ".tmp.mp4")
    try:
        tmp.unlink()  # 清掉上次中断留下的半成品
    except OSError:
        pass
    chosen = None
    for candidate in proxy_candidates():
        if cancelled():
            raise ProxyCancelled("已取消")
        progress(0, f"检测 {candidate['name']}")
        if _probe_candidate(media, candidate):
            chosen = candidate
            break
    if chosen is None:
        raise PreviewError("没有可用的解码/编码链路，无法生成预览代理")
    progress(1, f"生成预览代理：{chosen['name']}")
    cmd = _proxy_cmd(media, chosen, tmp)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    last_pct = 0
    try:
        for raw in proc.stdout:
            if cancelled():
                proc.kill()
                proc.wait()
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise ProxyCancelled("已取消")
            line = raw.decode("utf-8", "replace").strip()
            if duration_ms and line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                pct = max(0, min(99, int(us / (duration_ms * 10))))
                if pct > last_pct:
                    last_pct = pct
                    progress(pct, f"生成预览代理 {pct}%")
        proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if cancelled():
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ProxyCancelled("已取消")
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 65536:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise PreviewError("ffmpeg 生成预览代理失败")
    st = media.stat()
    os.replace(tmp, out)
    meta = {"version": PROXY_VERSION, "source": media.name,
            "source_size": st.st_size, "source_mtime": st.st_mtime_ns,
            "duration_ms": int(duration_ms),
            "pipeline": chosen["name"], "proxy_size": out.stat().st_size}
    proxy_meta_path(workdir).write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    progress(100, "预览代理就绪")
    return meta
