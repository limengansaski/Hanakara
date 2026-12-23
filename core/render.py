"""⑥ 压制导出：ffmpeg 烧字幕 + NVEncC 编码 → 输出成品 mkv。

视频只编码一次；音轨可以「复制」或「自定义 WAV」：
    ffmpeg 解码 + 烧 main.ass → yuv4mpegpipe
      → NVEncC 编码 H.264/HEVC/AV1，支持 VBR/CBR → 纯视频 mkv
      → ffmpeg 复制视频 + 混入音轨：
          on vocal  ：源视频第 1 条音轨，可复制或 WAV 自定义
          off vocal ：分离出的伴奏 FLAC，可复制或 WAV 自定义
      → 工程目录下的 `【标签】歌名 - 歌手 - 原唱.mkv` / `... - 伴奏.mkv`

「复制」完全不重编码；「自定义」会解码成 WAV PCM，可选位深和采样率。
分离伴奏见 core/separate.py，使用 MiliKara 运行时自带的模型。
"""
from __future__ import annotations

import codecs
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import aspect, assfile, audio, projects, separate, settings, storage

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULTS = {
    "encoder": "nvenc",       # nvenc / amf / cpu
    "codec": "av1",           # av1 / hevc / h264
    "rate_mode": "cbr",       # vbr / cbr
    "bitrate": 5500,          # kbps
    "vbr_quality": 0,         # 0 = auto；VBR/CRF 质量 0-51
    "preset": "quality",      # performance / default / quality
    "depth": 8,               # 8 / 10
    "decode": "hw",           # hw / sw
    "gpu_device": "auto",     # auto / cpu / 0 / 1 ...
    "scale": "source",        # source / 1080p / 720p
    "burn": True,
    "gop": 0,                 # 0 = auto
    "custom": "",
    # 音频轨：两条都可保留，也可自定义参数
    "orig_enabled": True,
    "inst_enabled": True,
    "orig_keep": False,
    "inst_keep": False,
    "orig_format": "copy",    # copy / custom
    "orig_codec": "wav",      # wav / flac / alac / aac / opus / mp3
    "orig_depth": 24,         # 16 / 24 / 32
    "orig_rate": 48000,       # 44100 / 48000 / 88200 / 96000 / 192000
    "orig_bitrate": 320,      # kbps，有损编码时
    "orig_import": "",        # 导入文件路径，format=import 时
    "inst_format": "copy",
    "inst_codec": "wav",
    "inst_depth": 24,
    "inst_rate": 48000,
    "inst_bitrate": 320,
    "inst_import": "",
    # 输出
    "export_cover": True,
    "name": "",
}

CODEC_ORDER = ("av1", "hevc", "h264")
CODEC_NAMES = {"av1": "AV1", "hevc": "HEVC", "h264": "H.264"}
ENCODER_NAMES = {"nvenc": "NVENC", "amf": "AMD AMF", "cpu": "CPU"}
AUDIO_KINDS = {"orig": ("原唱", "on vocal"), "inst": ("伴奏", "off vocal")}
AUDIO_CODECS = ("wav", "flac", "alac", "aac", "opus", "mp3")
AUDIO_RATES = (44100, 48000, 88200, 96000, 192000)
AUDIO_DEPTHS = (16, 24, 32)
_TMP_VIDEO = "render_tmp_video.mkv"
_FRAMES_RE = re.compile(r"(\d+)\s+frames")
_OUT_TIME_US_RE = re.compile(r"^out_time_us=(\d+)$")
_FRAME_EQ_RE = re.compile(r"^frame=(\d+)$")
_CHANNELS = 2
_CPU_ENCODERS_CACHE: dict[str, dict[str, str]] = {}
_AMF_PROBE_CACHE: dict[str, tuple[dict[str, str], bool]] = {}
_NVENC_PROBE_CACHE: dict[str, dict[str, bool]] = {}


class RenderError(RuntimeError):
    """压制失败。"""


class Cancelled(RuntimeError):
    """用户取消。"""


# ---------------------------------------------------------------- 工具链
def _detect_cpu_encoders(ffmpeg: str) -> dict[str, str]:
    hit = _CPU_ENCODERS_CACHE.get(ffmpeg)
    if hit is not None:
        return dict(hit)
    fallback = {"h264": "libx264", "hevc": "libx265", "av1": "libaom-av1"}
    try:
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-encoders"],
            capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        text = (proc.stdout or b"").decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return fallback
    if proc.returncode != 0 or not text.strip():
        return fallback
    found: dict[str, str] = {}
    if re.search(r"\blibx264\b", text):
        found["h264"] = "libx264"
    if re.search(r"\blibx265\b", text):
        found["hevc"] = "libx265"
    if re.search(r"\blibsvtav1\b", text):
        found["av1"] = "libsvtav1"
    elif re.search(r"\blibaom-av1\b", text):
        found["av1"] = "libaom-av1"
    if not found:
        return fallback
    _CPU_ENCODERS_CACHE[ffmpeg] = found
    return dict(found)


def _detect_amf_encoders(ffmpeg: str) -> tuple[dict[str, str], bool]:
    """探测本机 AMD 显卡/APU 核显实际可用的 AMF 硬件编码器与 HEVC 10-bit 支持。"""
    hit = _AMF_PROBE_CACHE.get(ffmpeg)
    if hit is not None:
        return dict(hit[0]), hit[1]
    try:
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-encoders"],
            capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        text = (proc.stdout or b"").decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return {}, False
    if proc.returncode != 0 or not text.strip():
        return {}, False

    found: dict[str, str] = {}
    for codec, enc in (("h264", "h264_amf"), ("hevc", "hevc_amf"), ("av1", "av1_amf")):
        if not re.search(rf"\b{re.escape(enc)}\b", text):
            continue
        try:
            probe_cmd = [
                ffmpeg, "-v", "error", "-f", "lavfi",
                "-i", "color=c=black:s=320x180:r=24:d=0.08",
                "-c:v", enc, "-pix_fmt", "yuv420p", "-f", "null", "-",
            ]
            p = subprocess.run(
                probe_cmd, capture_output=True, timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
            if p.returncode == 0:
                found[codec] = enc
        except (OSError, subprocess.TimeoutExpired):
            continue

    hevc_10bit = False
    if "hevc" in found:
        try:
            p10 = subprocess.run(
                [
                    ffmpeg, "-v", "error", "-f", "lavfi",
                    "-i", "color=c=black:s=320x180:r=24:d=0.08",
                    "-c:v", "hevc_amf", "-profile", "main10",
                    "-pix_fmt", "p010le", "-f", "null", "-",
                ],
                capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )
            hevc_10bit = p10.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass

    _AMF_PROBE_CACHE[ffmpeg] = (dict(found), hevc_10bit)
    return dict(found), hevc_10bit


def _detect_nvenc_codecs(nvenc: str) -> dict[str, bool]:
    """探测本机 NVIDIA 显卡与 NVEncC 支持的视频编码格式。"""
    if not nvenc or not Path(nvenc).is_file():
        return {c: False for c in CODEC_ORDER}
    hit = _NVENC_PROBE_CACHE.get(nvenc)
    if hit is not None:
        return dict(hit)
    fallback = {c: False for c in CODEC_ORDER}
    try:
        proc = subprocess.run(
            [nvenc, "--check-features"],
            capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        text = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return fallback
    if proc.returncode != 0 or not text.strip():
        return fallback
    found = {
        "av1": bool(re.search(r"Codec:\s*AV1\b", text, re.IGNORECASE)),
        "hevc": bool(re.search(r"Codec:\s*H\.265/HEVC\b", text, re.IGNORECASE)),
        "h264": bool(re.search(r"Codec:\s*H\.264/AVC\b", text, re.IGNORECASE)),
    }
    if not any(found.values()):
        return fallback
    _NVENC_PROBE_CACHE[nvenc] = dict(found)
    return dict(found)


def supported_codecs_for_encoder(encoder: str, info: dict | None = None) -> dict[str, bool]:
    """返回指定编码器对 (av1, hevc, h264) 的支持情况。"""
    tinfo = info or toolchain_info()
    enc = str(encoder or "nvenc").strip().lower()
    if enc == "amf":
        amf_encs = tinfo.get("amf_encoders") or {}
        return {c: (c in amf_encs) for c in CODEC_ORDER}
    if enc == "cpu":
        cpu_encs = tinfo.get("cpu_encoders") or {}
        return {c: (c in cpu_encs) for c in CODEC_ORDER}
    if not tinfo.get("nvenc_ok"):
        return {c: False for c in CODEC_ORDER}
    nv_codecs = tinfo.get("nvenc_codecs")
    if isinstance(nv_codecs, dict):
        return {c: bool(nv_codecs.get(c)) for c in CODEC_ORDER}
    return _detect_nvenc_codecs(str(tinfo.get("nvenc") or ""))


def preferred_codec_for_encoder(encoder: str, current: str = "av1",
                                info: dict | None = None) -> str:
    sup = supported_codecs_for_encoder(encoder, info=info)
    cur = str(current or "av1").strip().lower()
    if cur in sup and sup[cur]:
        return cur
    for c in CODEC_ORDER:
        if sup.get(c):
            return c
    return "h264"


def toolchain_info() -> dict:
    root = storage.program_dir()
    nvenc = root / "tools" / "NVEncC" / "NVEncC64.exe"
    ffmpeg = shutil.which("ffmpeg")
    nvenc_exists = nvenc.is_file()
    amf_encs, amf_10bit = _detect_amf_encoders(ffmpeg) if ffmpeg else ({}, False)
    nvenc_codecs = _detect_nvenc_codecs(str(nvenc)) if nvenc_exists else {c: False for c in CODEC_ORDER}
    info = {
        "ok": False,
        "reason": "",
        "nvenc": str(nvenc) if nvenc_exists else "",
        "ffmpeg": ffmpeg or "",
        "version": "",
        "ffmpeg_ok": bool(ffmpeg),
        "nvenc_ok": bool(nvenc_exists and ffmpeg and any(nvenc_codecs.values())),
        "nvenc_codecs": nvenc_codecs,
        "amf_ok": bool(amf_encs),
        "amf_encoders": amf_encs,
        "amf_10bit_ok": amf_10bit,
        "cpu_ok": bool(ffmpeg),
        "cpu_encoders": _detect_cpu_encoders(ffmpeg) if ffmpeg else {},
    }
    if not ffmpeg:
        info["reason"] = "PATH 里找不到 ffmpeg"
        return info
    if not nvenc_exists:
        info["reason"] = (
            f"缺少 NVEncC：{nvenc}，可切换为 AMD AMF 或 CPU 软编"
            if amf_encs else f"缺少 NVEncC：{nvenc}，可切换为 CPU 软编"
        )
    else:
        try:
            proc = subprocess.run([str(nvenc), "--version"], capture_output=True,
                                  timeout=30, creationflags=CREATE_NO_WINDOW)
            text = (proc.stdout or proc.stderr).decode("utf-8", "replace")
            first = text.strip().splitlines()[0] if text.strip() else ""
            info["version"] = first[:120]
        except (OSError, subprocess.TimeoutExpired):
            pass
    info["ok"] = True
    return info


def _probe(media: Path) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RenderError("PATH 里找不到 ffprobe，无法读取视频信息")
    cmd = [ffprobe, "-v", "error",
           "-show_entries", ("stream=codec_type,codec_name,width,height,"
                             "r_frame_rate,sample_rate,channels,bit_rate,"
                             "sample_aspect_ratio,display_aspect_ratio:"
                             "stream_tags=rotate:stream_side_data=rotation:"
                             "format=duration"),
           "-of", "json", str(media)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RenderError(f"ffprobe 读取视频失败：{exc}") from None
    if proc.returncode != 0:
        raise RenderError("ffprobe 读取视频失败")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio_s = next((s for s in streams if s.get("codec_type") == "audio"), {})
        duration = float((data.get("format") or {}).get("duration") or 0)
        num, _, den = str(video.get("r_frame_rate") or "0/1").partition("/")
        den_f = float(den or 0)
        fps = float(num or 0) / den_f if den_f else 0.0
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        display_w, display_h = width, height
        canvas_w, canvas_h = width, height
        rotation = aspect.rotation_from_stream(video)
        try:
            plan = aspect.plan_canvas(
                width, height, sar=video.get("sample_aspect_ratio"),
                dar=video.get("display_aspect_ratio"), rotation=rotation)
            display_w, display_h = int(round(plan.display_w)), int(round(plan.display_h))
            canvas_w, canvas_h = plan.target_w, plan.target_h
            rotation = plan.rotation
        except (TypeError, ValueError):
            pass
        return {"duration_s": duration, "fps": fps,
                "width": width, "height": height,
                "display_width": display_w, "display_height": display_h,
                "canvas_width": canvas_w, "canvas_height": canvas_h,
                "rotation": rotation,
                "audio": {"codec": str(audio_s.get("codec_name") or ""),
                          "sample_rate": int(audio_s.get("sample_rate") or 0),
                          "channels": int(audio_s.get("channels") or 0),
                          "bit_rate": int(audio_s.get("bit_rate") or 0)}}
    except (ValueError, KeyError):
        raise RenderError("ffprobe 输出解析失败") from None


_AUDIO_PROBE_CACHE: dict[str, tuple[int, int, dict]] = {}


def _probe_audio_file(path: str | Path) -> dict:
    f = Path(path)
    try:
        st = f.stat()
    except OSError:
        return {}
    key = str(f.resolve())
    hit = _AUDIO_PROBE_CACHE.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return dict(hit[2])
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    cmd = [ffprobe, "-v", "error", "-select_streams", "a:0",
           "-show_entries",
           ("stream=codec_name,sample_rate,channels,bit_rate,"
            "bits_per_sample,bits_per_raw_sample,sample_fmt:"
            "format=duration,size"),
           "-of", "json", str(f)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
        stream = (data.get("streams") or [{}])[0]
        fmt = data.get("format") or {}
        info = {"codec": str(stream.get("codec_name") or ""),
                "sample_rate": int(stream.get("sample_rate") or 0),
                "channels": int(stream.get("channels") or 0),
                "bit_rate": int(stream.get("bit_rate") or 0),
                "bits": int(stream.get("bits_per_sample")
                            or stream.get("bits_per_raw_sample") or 0),
                "sample_fmt": str(stream.get("sample_fmt") or ""),
                "duration_s": float(fmt.get("duration") or 0),
                "size": int(fmt.get("size") or st.st_size)}
    except (ValueError, KeyError, TypeError):
        return {}
    _AUDIO_PROBE_CACHE[key] = (st.st_mtime_ns, st.st_size, dict(info))
    return info


# ---------------------------------------------------------------- 输出命名
def _safe_name(text: str) -> str:
    text = str(text or "").replace("/", "／")   # 文件名里不能有半角斜杠
    text = re.sub(r'[\\:*?"<>|]+', "_", text).strip(" .")
    return text or "未命名"


def base_name(project: dict, plan: dict | None = None) -> str:
    custom = str((plan or {}).get("name") or "").strip()
    if custom:
        return _safe_name(custom)
    meta = project.get("meta") or {}
    title = _safe_name(meta.get("title") or "未命名")
    artist = _safe_name(meta.get("artist") or "")
    return f"{title} - {artist}" if artist else title


def planned_outputs(project: dict, params: dict | None = None) -> list[dict]:
    """按参数算出要导出哪些文件，路径可以是还没生成的。"""
    plan = _plan(params)
    base = base_name(project, plan)
    d = projects.project_dir(project)
    items: list[dict] = []
    for kind in ("orig", "inst"):
        if not plan[f"{kind}_enabled"]:
            continue
        label = AUDIO_KINDS[kind][0]
        items.append({
            "kind": kind,
            "label": label,
            "format": plan[f"{kind}_format"],
            "codec": plan[f"{kind}_codec"],
            "depth": plan[f"{kind}_depth"],
            "rate": plan[f"{kind}_rate"],
            "bitrate": plan[f"{kind}_bitrate"],
            "keep": plan[f"{kind}_keep"],
            "import": plan[f"{kind}_import"],
            "path": str(d / f"{base} - {label}.mkv"),
        })
    return items


# ---------------------------------------------------------------- 参数
def audio_suffix(item: dict, source_codec: str = "") -> str:
    """单独音轨文件的扩展名，复制时尽量保持源容器。"""
    if item.get("format") == "custom":
        c = str(item.get("codec") or "wav").lower()
        return {
            "wav": ".wav", "flac": ".flac", "alac": ".m4a",
            "aac": ".aac", "opus": ".opus", "mp3": ".mp3",
        }.get(c, ".wav")
    if item.get("format") == "import":
        codec = (source_codec or "").lower()
        if codec.startswith("pcm"):
            return ".wav"
        if codec == "flac":
            return ".flac"
        if codec == "aac":
            return ".aac"
        if codec == "opus":
            return ".opus"
        if codec == "mp3":
            return ".mp3"
        return ".mka"
    if item["kind"] == "inst":
        return ".flac"
    codec = (source_codec or "").lower()
    return ".aac" if codec in ("aac",) else (".flac" if codec == "flac" else ".mka")


def audio_path_for(item: dict, source_codec: str = "") -> Path:
    return Path(item["path"]).with_suffix(audio_suffix(item, source_codec))


def _audio_encode_args(item: dict) -> tuple[list[str], str]:
    """返回自定义音轨的 (ffmpeg 参数列表, 编码标识)。"""
    codec = str(item.get("codec") or "wav").lower()
    rate = int(item.get("rate") or 48000)
    depth = int(item.get("depth") or 24)
    bitrate = int(item.get("bitrate") or 320)
    if codec == "flac":
        if depth >= 24:
            return ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
                    "-ar", str(rate), "-ac", str(_CHANNELS)], "flac"
        return ["-c:a", "flac", "-sample_fmt", "s16", "-bits_per_raw_sample", "16",
                "-ar", str(rate), "-ac", str(_CHANNELS)], "flac"
    if codec == "alac":
        fmt = "s32p" if depth >= 24 else "s16p"
        return ["-c:a", "alac", "-sample_fmt", fmt,
                "-ar", str(rate), "-ac", str(_CHANNELS)], "alac"
    if codec == "aac":
        return ["-c:a", "aac", "-b:a", f"{bitrate}k",
                "-ar", str(min(96000, rate)), "-ac", str(_CHANNELS)], "aac"
    if codec == "opus":
        return ["-c:a", "libopus", "-b:a", f"{bitrate}k",
                "-ar", "48000", "-ac", str(_CHANNELS)], "opus"
    if codec == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", f"{min(320, bitrate)}k",
                "-ar", str(min(48000, rate)), "-ac", str(_CHANNELS)], "mp3"
    if depth >= 32:
        pcm = "pcm_f32le"
    elif depth >= 24:
        pcm = "pcm_s24le"
    else:
        pcm = "pcm_s16le"
    return ["-c:a", pcm, "-ar", str(rate), "-ac", str(_CHANNELS)], pcm


def _extract_audio(src: Path, out: Path, item: dict, log) -> int:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src),
           "-map", "0:a:0", "-vn"]
    if item.get("format") == "custom":
        a_args, _ = _audio_encode_args(item)
        cmd += a_args
    else:
        cmd += ["-c:a", "copy"]
    cmd.append(str(out))
    log(f"› 提取音轨 {out.name}")
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=1800,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RenderError(f"提取音轨失败：{exc}") from None
    if proc.returncode != 0 or not out.is_file():
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RenderError("提取音轨失败：" + (err[-1] if err else "未知错误"))
    return out.stat().st_size


def _plan(params: dict) -> dict:
    p = {**DEFAULTS, **(params or {})}
    enc_raw = str(p.get("encoder") or "nvenc").lower()
    encoder = enc_raw if enc_raw in ("nvenc", "amf", "cpu") else "nvenc"
    codec = str(p.get("codec") or "hevc").lower()
    if codec not in CODEC_NAMES:
        codec = "hevc"
    rate = str(p.get("rate_mode") or "vbr").lower()
    preset = str(p.get("preset") or "quality").lower()
    if preset not in ("performance", "default", "quality"):
        preset = "quality"
    depth = 10 if int(p.get("depth") or 8) >= 10 and codec in ("hevc", "av1") else 8
    scale = str(p.get("scale") or "source").lower()
    gpu_device = (
        settings.load_gpu_device({"gpu_device": p.get("gpu_device")})
        if (params and "gpu_device" in params)
        else settings.load_gpu_device()
    )
    decode = (
        "sw"
        if gpu_device == "cpu" or str(p.get("decode") or "hw").lower() == "sw"
        else "hw"
    )

    def audio_format(key: str) -> str:
        raw = str(p.get(key) or "copy").lower()
        if raw == "import":
            return "import"
        return "custom" if raw in ("wav", "custom") else "copy"

    def audio_codec(key: str) -> str:
        c = str(p.get(key) or "wav").lower()
        return c if c in AUDIO_CODECS else "wav"

    def audio_bitrate(key: str) -> int:
        try:
            return max(64, min(512, int(p.get(key) or 320)))
        except (TypeError, ValueError):
            return 320

    def audio_depth(key: str) -> int:
        try:
            d = int(p.get(key) or 24)
            if d >= 32:
                return 32
            return 24 if d >= 24 else 16
        except (TypeError, ValueError):
            return 24

    def audio_rate(key: str) -> int:
        try:
            r = int(p.get(key) or 48000)
            return r if r in AUDIO_RATES else 48000
        except (TypeError, ValueError):
            return 48000

    def flag(key: str, default: bool = True) -> bool:
        return bool(p.get(key, default))

    return {
        "encoder": encoder,
        "codec": codec, "rate_mode": "cbr" if rate == "cbr" else "vbr",
        "bitrate": max(100, int(p.get("bitrate") or 800)),
        "vbr_quality": max(0.0, min(63.0, float(p.get("vbr_quality") or 0))),
        "preset": preset, "depth": depth,
        "decode": decode,
        "gpu_device": gpu_device,
        "scale": scale if scale in ("1080p", "720p") else "source",
        "burn": bool(p.get("burn", True)),
        "gop": max(0, int(p.get("gop") or 0)),
        "custom": str(p.get("custom") or "").strip(),
        "orig_enabled": flag("orig_enabled"),
        "inst_enabled": flag("inst_enabled"),
        "orig_keep": flag("orig_keep"),
        "inst_keep": flag("inst_keep"),
        "orig_format": audio_format("orig_format"),
        "orig_codec": audio_codec("orig_codec"),
        "orig_depth": audio_depth("orig_depth"),
        "orig_rate": audio_rate("orig_rate"),
        "orig_bitrate": audio_bitrate("orig_bitrate"),
        "orig_import": str(p.get("orig_import") or "").strip(),
        "inst_format": audio_format("inst_format"),
        "inst_codec": audio_codec("inst_codec"),
        "inst_depth": audio_depth("inst_depth"),
        "inst_rate": audio_rate("inst_rate"),
        "inst_bitrate": audio_bitrate("inst_bitrate"),
        "inst_import": str(p.get("inst_import") or "").strip(),
        "export_cover": bool(p.get("export_cover", False)),
        "name": str(p.get("name") or "").strip(),
    }


def _scale_size(plan: dict, probe: dict) -> tuple[int, int] | None:
    if plan["scale"] == "source":
        return None
    w, h = (1920, 1080) if plan["scale"] == "1080p" else (1280, 720)
    return (w, h)


def _build_vf(workdir: Path, plan: dict, probe: dict) -> list[str]:
    vf = []
    target = _scale_size(plan, probe)
    if target:
        vf.append(f"scale={target[0]}:{target[1]}:flags=lanczos")
    if plan["burn"]:
        play_res = assfile.read_play_res(Path(workdir) / "main.ass")
        if play_res is not None:
            vf.append(f"ass=main.ass:original_size={play_res[0]}x{play_res[1]}")
        else:
            vf.append("ass=main.ass")
    return vf


def ffmpeg_prep_command(media: Path, workdir: Path, plan: dict, probe: dict) -> list[str]:
    """ffmpeg：解码 + 烧字幕 + 缩放 → y4m 到 stdout。"""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    vf = _build_vf(workdir, plan, probe)
    fps = round(float(probe.get("fps") or 30.0), 3) or 30.0
    cmd = [ffmpeg, "-v", "error", "-nostdin"]
    gpu_vendor, gpu_idx = settings.parse_gpu_device(plan.get("gpu_device"))
    if plan["decode"] == "hw" and gpu_vendor != "cpu":
        if gpu_vendor in ("amd", "intel"):
            cmd += ["-hwaccel", "d3d11va"]
            dx = settings.dxgi_device_index(gpu_vendor, gpu_idx)
            if dx is not None:
                cmd += ["-hwaccel_device", dx]
        else:
            cmd += ["-hwaccel", "cuda"]
            if gpu_vendor == "nvidia" and gpu_idx.isdigit():
                cmd += ["-hwaccel_device", gpu_idx]
    cmd += ["-i", str(media), "-an", "-sn"]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-fps_mode", "cfr", "-r", f"{fps:g}",
            "-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", "-"]
    return cmd


def nvenc_command(plan: dict, out: Path) -> list[str]:
    nvenc = toolchain_info()["nvenc"]
    cmd = [nvenc, "--y4m", "-i", "-", "--codec", plan["codec"],
           "--preset", plan["preset"]]
    gpu_vendor, gpu_idx = settings.parse_gpu_device(plan.get("gpu_device"))
    if gpu_vendor == "nvidia" and gpu_idx.isdigit():
        cmd += ["--device", gpu_idx]
    if plan["rate_mode"] == "cbr":
        cmd += ["--cbr", str(plan["bitrate"])]
    else:
        cmd += ["--vbr", str(plan["bitrate"])]
        if plan["vbr_quality"] > 0:
            cmd += ["--vbr-quality", f"{plan['vbr_quality']:g}"]
    if plan["depth"] >= 10:
        cmd += ["--output-depth", "10"]
    if plan["gop"] > 0:
        cmd += ["--gop-len", str(plan["gop"])]
    if plan["custom"]:
        cmd += _split_custom_args(plan["custom"])
    cmd += ["-o", str(out)]
    return cmd


def _split_custom_args(text: str) -> list[str]:
    try:
        tokens = shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return text.split()
    if os.name == "nt":
        out: list[str] = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                tok = tok[1:-1]
            if tok:
                out.append(tok)
        return out
    return tokens


def ffmpeg_cpu_command(
    media: Path,
    workdir: Path,
    plan: dict,
    probe: dict,
    out: Path,
    cpu_encoders: dict[str, str] | None = None,
) -> list[str]:
    """纯 CPU 软编单进程命令，使用 libx264 / libx265 / libsvtav1 或 libaom-av1。"""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    enc_map = cpu_encoders or _detect_cpu_encoders(ffmpeg)
    codec = plan["codec"]
    vcodec = enc_map.get(codec) or {
        "h264": "libx264", "hevc": "libx265", "av1": "libaom-av1",
    }[codec]
    vf = _build_vf(workdir, plan, probe)
    fps = round(float(probe.get("fps") or 30.0), 3) or 30.0
    br = int(plan["bitrate"])
    q = float(plan["vbr_quality"])
    preset_key = plan["preset"]

    cmd = [ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(media), "-an", "-sn"]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-fps_mode", "cfr", "-r", f"{fps:g}"]

    pix_fmt = "yuv420p10le" if (plan["depth"] >= 10 and codec in ("hevc", "av1")) else "yuv420p"
    cmd += ["-c:v", vcodec]
    if vcodec == "libx264":
        p_map = {"quality": "slow", "default": "medium", "performance": "veryfast"}
        cmd += ["-preset", p_map[preset_key], "-pix_fmt", "yuv420p"]
        if plan["rate_mode"] == "cbr":
            cmd += ["-b:v", f"{br}k", "-minrate", f"{br}k",
                    "-maxrate", f"{br}k", "-bufsize", f"{br * 2}k"]
        elif q > 0:
            cmd += ["-crf", f"{min(51.0, q):g}"]
        else:
            cmd += ["-b:v", f"{br}k", "-maxrate", f"{int(br * 1.5)}k",
                    "-bufsize", f"{br * 2}k"]
    elif vcodec == "libx265":
        p_map = {"quality": "slow", "default": "medium", "performance": "faster"}
        cmd += ["-preset", p_map[preset_key], "-pix_fmt", pix_fmt,
                "-x265-params", "log-level=error"]
        if plan["rate_mode"] == "cbr":
            cmd += ["-b:v", f"{br}k", "-minrate", f"{br}k",
                    "-maxrate", f"{br}k", "-bufsize", f"{br * 2}k"]
        elif q > 0:
            cmd += ["-crf", f"{min(51.0, q):g}"]
        else:
            cmd += ["-b:v", f"{br}k", "-maxrate", f"{int(br * 1.5)}k",
                    "-bufsize", f"{br * 2}k"]
    elif vcodec == "libsvtav1":
        p_map = {"quality": "5", "default": "7", "performance": "10"}
        cmd += ["-preset", p_map[preset_key], "-pix_fmt", pix_fmt]
        if plan["rate_mode"] == "cbr":
            cmd += ["-b:v", f"{br}k", "-maxrate", f"{br}k",
                    "-bufsize", f"{br * 2}k"]
        elif q > 0:
            cmd += ["-crf", f"{min(63.0, q):g}"]
        else:
            cmd += ["-b:v", f"{br}k"]
    else:  # libaom-av1
        p_map = {"quality": "4", "default": "6", "performance": "8"}
        cmd += ["-cpu-used", p_map[preset_key], "-row-mt", "1", "-pix_fmt", pix_fmt]
        if plan["rate_mode"] == "cbr":
            cmd += ["-b:v", f"{br}k", "-minrate", f"{br}k",
                    "-maxrate", f"{br}k", "-bufsize", f"{br * 2}k"]
        elif q > 0:
            cmd += ["-crf", f"{min(63.0, q):g}", "-b:v", "0"]
        else:
            cmd += ["-b:v", f"{br}k"]

    if plan["gop"] > 0:
        cmd += ["-g", str(plan["gop"])]
    if plan["custom"]:
        cmd += _split_custom_args(plan["custom"])
    cmd += ["-progress", "pipe:1", "-nostats", str(out)]
    return cmd


def ffmpeg_amf_command(
    media: Path,
    workdir: Path,
    plan: dict,
    probe: dict,
    out: Path,
    amf_encoders: dict[str, str] | None = None,
) -> list[str]:
    """AMD 显卡 / Ryzen APU 核显 AMF 硬件编码单进程命令。"""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    enc_map = amf_encoders or _detect_amf_encoders(ffmpeg)[0]
    codec = plan["codec"]
    vcodec = enc_map.get(codec) or f"{codec}_amf"
    vf = _build_vf(workdir, plan, probe)
    fps = round(float(probe.get("fps") or 30.0), 3) or 30.0
    br = int(plan["bitrate"])
    q = float(plan["vbr_quality"])
    q_map = {"quality": "quality", "default": "balanced", "performance": "speed"}
    q_preset = q_map[plan["preset"]]

    cmd = [ffmpeg, "-v", "error", "-nostdin", "-y"]
    gpu_vendor, gpu_idx = settings.parse_gpu_device(plan.get("gpu_device"))
    if plan["decode"] == "hw" and gpu_vendor != "cpu":
        amd_dx = settings.dxgi_device_index("amd", gpu_idx if gpu_vendor == "amd" else "0")
        if amd_dx is not None:
            cmd += ["-hwaccel", "d3d11va", "-hwaccel_device", amd_dx]
    cmd += ["-i", str(media), "-an", "-sn"]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-fps_mode", "cfr", "-r", f"{fps:g}", "-c:v", vcodec, "-quality", q_preset]

    if plan["depth"] >= 10 and codec == "hevc":
        cmd += ["-profile", "main10", "-pix_fmt", "p010le"]
    elif plan["depth"] >= 10 and codec == "av1":
        cmd += ["-pix_fmt", "p010le"]
    else:
        cmd += ["-pix_fmt", "yuv420p"]

    if plan["rate_mode"] == "cbr":
        cmd += ["-rc", "cbr", "-b:v", f"{br}k",
                "-maxrate", f"{br}k", "-bufsize", f"{br * 2}k"]
    elif q > 0:
        cmd += ["-rc", "qvbr", "-qvbr_quality_level",
                f"{max(1, min(51, int(round(q))))}", "-b:v", f"{br}k"]
    else:
        cmd += ["-rc", "vbr_peak", "-b:v", f"{br}k",
                "-maxrate", f"{int(br * 1.5)}k", "-bufsize", f"{br * 2}k"]

    if plan["gop"] > 0:
        cmd += ["-g", str(plan["gop"])]
    if plan["custom"]:
        cmd += _split_custom_args(plan["custom"])
    cmd += ["-progress", "pipe:1", "-nostats", str(out)]
    return cmd


# ---------------------------------------------------------------- 执行
def _pump_lines(stream, sink: list, limit: int = 60, progress=None) -> None:
    """把子进程输出按回车/换行切行；NVEncC 的进度条只回车不换行。"""
    buf = ""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    splitter = "[" + chr(13) + chr(10) + "]"
    try:
        while True:
            chunk = stream.read(256)
            if not chunk:
                break
            buf += decoder.decode(chunk)
            parts = re.split(splitter, buf)
            buf = parts.pop()
            for part in parts:
                text = part.strip()
                if not text:
                    continue
                sink.append(text)
                del sink[:-limit]
                if progress is not None:
                    progress(text)
    except (OSError, ValueError):
        pass
    finally:
        buf += decoder.decode(b"", final=True)
        text = buf.strip()
        if text:
            sink.append(text)
            del sink[:-limit]
            if progress is not None:
                progress(text)


def _cleanup_procs(procs: tuple, threads: tuple, tmp_video: Path | None) -> None:
    for proc in procs:
        if proc is None:
            continue
        try:
            proc.kill()
        except OSError:
            pass
    for proc in procs:
        if proc is None:
            continue
        for pipe in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        try:
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
    for t in threads:
        if t is not None:
            t.join(timeout=3)
    if tmp_video is not None:
        _unlink(tmp_video)


def _run_ffmpeg_single_pipeline(
    ff_cmd: list[str],
    label: str,
    workdir: Path,
    probe: dict,
    tmp_video: Path,
    progress,
    log,
    cancelled,
) -> dict:
    enc_idx = ff_cmd.index("-c:v") + 1 if "-c:v" in ff_cmd else -1
    enc_name = ff_cmd[enc_idx] if enc_idx >= 0 else label
    log(f"› {label}：{enc_name}")
    fps = probe["fps"] or 30.0
    total_frames = max(1, int(round(probe["duration_s"] * fps)))
    duration_us = max(1, int(round(probe["duration_s"] * 1_000_000)))

    ff_proc = subprocess.Popen(
        ff_cmd, cwd=str(workdir), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )
    ff_tail: list[str] = []
    prog_tail: list[str] = []
    last_pct = -1

    def prog_cb(text: str) -> None:
        nonlocal last_pct
        m_us = _OUT_TIME_US_RE.match(text)
        m_fr = _FRAME_EQ_RE.match(text) if not m_us else None
        pct = None
        if m_us:
            pct = 2 + int(int(m_us.group(1)) * 76 / duration_us)
        elif m_fr:
            pct = 2 + int(int(m_fr.group(1)) * 76 / total_frames)
        if pct is not None:
            pct = max(0, min(80, pct))
            if pct != last_pct:
                last_pct = pct
                progress(pct, f"编码 {pct}%")

    t_out = threading.Thread(target=_pump_lines, args=(ff_proc.stdout, prog_tail),
                             kwargs={"progress": prog_cb}, daemon=True)
    t_err = threading.Thread(target=_pump_lines, args=(ff_proc.stderr, ff_tail),
                             daemon=True)
    t_out.start()
    t_err.start()
    started = time.monotonic()
    while True:
        if cancelled():
            try:
                ff_proc.kill()
            except OSError:
                pass
            try:
                ff_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            t_out.join(timeout=3)
            t_err.join(timeout=3)
            _unlink(tmp_video)
            raise Cancelled()
        if ff_proc.poll() is not None:
            break
        time.sleep(0.1)
        if time.monotonic() - started > 12 * 3600:
            _cleanup_procs((ff_proc,), (t_out, t_err), tmp_video)
            raise RenderError(f"{label} 超时：>12 小时")
    ff_code = ff_proc.wait()
    t_out.join(timeout=3)
    t_err.join(timeout=3)
    if cancelled():
        _unlink(tmp_video)
        raise Cancelled()
    if ff_code != 0 or not tmp_video.is_file() or tmp_video.stat().st_size < 256:
        _unlink(tmp_video)
        tail = " | ".join((ff_tail or ["未知错误"])[-4:])
        raise RenderError(f"{label} 失败，退出码 {ff_code}：{tail[:400]}")
    return probe


def _run_cpu_pipeline(media: Path, workdir: Path, plan: dict, probe: dict,
                      tmp_video: Path, progress, log, cancelled) -> dict:
    ff_cmd = ffmpeg_cpu_command(media, workdir, plan, probe, tmp_video)
    return _run_ffmpeg_single_pipeline(
        ff_cmd, "ffmpeg CPU 软编", workdir, probe, tmp_video, progress, log, cancelled,
    )


def _run_amf_pipeline(media: Path, workdir: Path, plan: dict, probe: dict,
                      tmp_video: Path, progress, log, cancelled) -> dict:
    ff_cmd = ffmpeg_amf_command(media, workdir, plan, probe, tmp_video)
    return _run_ffmpeg_single_pipeline(
        ff_cmd, "ffmpeg AMD AMF 硬编", workdir, probe, tmp_video, progress, log, cancelled,
    )


def _run_pipeline(project: dict, workdir: Path, plan: dict, tmp_video: Path,
                  progress, log, cancelled) -> dict:
    media = audio.project_media(project)
    if not media:
        raise RenderError("工程里没有视频/音频")
    probe = _probe(media)
    if probe["duration_s"] <= 0:
        raise RenderError("读不到视频时长")
    if plan["encoder"] == "cpu":
        return _run_cpu_pipeline(media, workdir, plan, probe, tmp_video,
                                 progress, log, cancelled)
    if plan["encoder"] == "amf":
        return _run_amf_pipeline(media, workdir, plan, probe, tmp_video,
                                 progress, log, cancelled)
    fps = probe["fps"] or 30.0
    total_frames = max(1, int(round(probe["duration_s"] * fps)))
    ff_cmd = ffmpeg_prep_command(media, workdir, plan, probe)
    ne_cmd = nvenc_command(plan, tmp_video)
    log("› ffmpeg → " + Path(ne_cmd[0]).name + "：" + plan["codec"])

    ff_proc = subprocess.Popen(ff_cmd, cwd=str(workdir), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=CREATE_NO_WINDOW)
    try:
        ne_proc = subprocess.Popen(ne_cmd, cwd=str(workdir),
                                   stdin=ff_proc.stdout, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT,
                                   creationflags=CREATE_NO_WINDOW)
    except OSError as exc:
        _cleanup_procs((ff_proc,), (), tmp_video)
        raise RenderError(f"启动 NVEncC 失败：{exc}") from exc
    ff_proc.stdout.close()  # 让 ffmpeg 只把管道交给 NVEncC

    ne_tail: list[str] = []
    ff_tail: list[str] = []
    last_pct = -1

    def ne_progress(text: str) -> None:
        nonlocal last_pct
        match = _FRAMES_RE.search(text)
        if match:
            pct = 2 + int(int(match.group(1)) * 76 / total_frames)
            pct = max(0, min(80, pct))
            if pct != last_pct:
                last_pct = pct
                progress(pct, f"编码 {pct}%")

    t_ne = threading.Thread(target=_pump_lines, args=(ne_proc.stdout, ne_tail),
                            kwargs={"progress": ne_progress}, daemon=True)
    t_ff = threading.Thread(target=_pump_lines, args=(ff_proc.stderr, ff_tail),
                            daemon=True)
    t_ne.start()
    t_ff.start()
    started = time.monotonic()
    while True:
        if cancelled():
            for proc in (ne_proc, ff_proc):
                try:
                    proc.kill()
                except OSError:
                    pass
            for proc in (ne_proc, ff_proc):
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            t_ne.join(timeout=3)
            t_ff.join(timeout=3)
            _unlink(tmp_video)
            raise Cancelled()
        if ne_proc.poll() is not None and ff_proc.poll() is not None:
            break
        time.sleep(0.1)
        if time.monotonic() - started > 6 * 3600:
            _cleanup_procs((ne_proc, ff_proc), (t_ne, t_ff), tmp_video)
            raise RenderError("编码超时：>6 小时")
    ne_code = ne_proc.wait()
    ff_code = ff_proc.wait()
    t_ne.join(timeout=3)
    t_ff.join(timeout=3)
    if cancelled():
        _unlink(tmp_video)
        raise Cancelled()
    if ne_code != 0 or not tmp_video.is_file() or tmp_video.stat().st_size < 65536:
        _unlink(tmp_video)
        tail = " | ".join((ne_tail or ff_tail or ["未知错误"])[-4:])
        raise RenderError(f"NVEncC 编码失败，退出码 {ne_code}：{tail[:400]}")
    if ff_code != 0:
        _unlink(tmp_video)
        tail = " | ".join((ff_tail or ["未知错误"])[-4:])
        raise RenderError(f"ffmpeg 解码/烧字幕失败，退出码 {ff_code}：{tail[:400]}")
    return probe


def _mux(tmp_video: Path, audio_in: Path, out: Path, label: str,
         item: dict, log) -> dict:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    fmt = item.get("format") or "copy"
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(tmp_video), "-i", str(audio_in),
           "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"]
    if fmt == "custom":
        a_args, _ = _audio_encode_args(item)
        cmd += a_args
    else:
        cmd += ["-c:a", "copy"]
    cmd += ["-map_metadata", "-1", "-metadata:s:a:0", f"title={label}",
            "-metadata:s:a:0", "language=jpn", str(out)]
    log("› 混流 " + out.name)
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=1800,
                              creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RenderError(f"混流失败：{exc}") from None
    if proc.returncode != 0 or not out.is_file():
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RenderError("混流失败：" + (err[-1] if err else "未知错误"))
    return {"path": str(out), "size": out.stat().st_size}


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- 预览
def _duration_text(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60}m{seconds % 60:02d}s"


_MEDIA_INFO_CACHE: dict[str, tuple[int, int, dict]] = {}


def media_info(project: dict) -> dict:
    media = audio.project_media(project)
    if not media:
        return {}
    media = Path(media)
    try:
        st = media.stat()
    except OSError:
        return {}
    key = str(media.resolve())
    hit = _MEDIA_INFO_CACHE.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return dict(hit[2])
    try:
        info = _probe(media)
    except RenderError:
        return {}
    info["path"] = str(media)
    _MEDIA_INFO_CACHE[key] = (st.st_mtime_ns, st.st_size, dict(info))
    return dict(info)


def _audio_line(project: dict, info: dict, item: dict, plan: dict,
                duration: float) -> str:
    kind = item["kind"]
    if item["format"] == "import":
        path = item.get("import") or ""
        if not path or not Path(path).is_file():
            return "未选择导入文件"
        a = _probe_audio_file(path)
        if not a:
            return "导入文件读取失败"
        codec = (a.get("codec") or "").lower()
        rate = a.get("sample_rate") or 0
        kbps = int(a.get("bit_rate") or 0) // 1000
        bits = a.get("bits") or 0
        if codec.startswith("pcm"):
            if not bits:
                bits = 24 if "24" in (a.get("sample_fmt") or "") else 16
            return f"WAV・{bits} bits・{rate} Hz・{kbps} kbps"
        if codec == "flac":
            if not bits:
                bits = 24
            return f"FLAC・{bits} bits・{rate} Hz・{kbps} kbps"
        if codec == "aac":
            return f"AAC・{rate} Hz・{kbps} kbps"
        return f"{(codec or 'AUDIO').upper()}・{rate} Hz・{kbps} kbps"
    if item["format"] == "custom":
        rate = int(plan[f"{kind}_rate"])
        c = plan[f"{kind}_codec"]
        if c in ("aac", "opus", "mp3"):
            br = min(320, int(plan[f"{kind}_bitrate"])) if c == "mp3" else int(plan[f"{kind}_bitrate"])
            eff_rate = 48000 if c == "opus" else (min(48000, rate) if c == "mp3" else min(96000, rate))
            return f"{c.upper()}・{eff_rate} Hz・{br} kbps"
        depth = int(plan[f"{kind}_depth"])
        if c in ("flac", "alac"):
            depth = min(24, depth)
            kbps = int(rate * depth * _CHANNELS * 0.55 // 1000)
            return f"{c.upper()}・{depth} bits・{rate} Hz・~{kbps} kbps"
        kbps = rate * depth * _CHANNELS // 1000
        return f"WAV・{depth} bits・{rate} Hz・{kbps} kbps"
    if kind == "orig":
        a = info.get("audio") or {}
        codec = (a.get("codec") or "AAC").upper()
        rate = a.get("sample_rate") or 0
        bitrate = int(a.get("bit_rate") or 0)
        kbps = bitrate // 1000 if bitrate else 320
        return f"{codec}・{rate or '—'} Hz・{kbps} kbps"
    meta = separate.load_meta(project) or {}
    size = int(meta.get("instrumental_size") or 0)
    if not size:
        return "FLAC・24 bits・44100 Hz・分离未就绪"
    kbps = int(size * 8 / max(duration, 0.1) / 1000)
    rate = int(meta.get("sample_rate") or 44100)
    return f"FLAC・24 bits・{rate} Hz・{kbps} kbps"


def preview(project: dict, params: dict | None = None) -> dict:
    """⑥ 输出预览：每个保留音轨一个文件，含视频/音频参数与预计大小。"""
    info = media_info(project)
    duration = float(info.get("duration_s") or 0)
    plan = _plan(params)
    outputs = planned_outputs(project, plan)
    video_mb = plan["bitrate"] * 1000 / 8 * duration / 1048576
    fps = float(info.get("fps") or 0)
    fps_text = f"{fps:.0f}fps" if fps > 0 else ""
    enc_label = ENCODER_NAMES.get(plan["encoder"], "NVENC")
    if plan["encoder"] == "cpu" and plan["rate_mode"] == "vbr" and plan["vbr_quality"] > 0:
        rate_desc = f"CRF {plan['vbr_quality']:g}・约 {plan['bitrate']} kbps"
    elif plan["encoder"] == "amf" and plan["rate_mode"] == "vbr" and plan["vbr_quality"] > 0:
        rate_desc = f"QVBR {plan['vbr_quality']:g}・{plan['bitrate']} kbps"
    else:
        rate_desc = f"{plan['rate_mode'].upper()}・{plan['bitrate']} kbps"
    video_line = (
        f"{enc_label}・{CODEC_NAMES[plan['codec']]}・{rate_desc}・"
        f"{fps_text}・{_duration_text(duration)} - "
        f"{video_mb:.0f}MB")
    items = []
    total = 0.0
    for item in outputs:
        audio_line = _audio_line(project, info, item, plan, duration)
        if item["format"] == "import":
            a = _probe_audio_file(item.get("import") or "")
            audio_mb = int(a.get("size") or 0) / 1048576
            codec = str(a.get("codec") or "")
        elif item["format"] == "custom":
            c = item["codec"]
            if c in ("aac", "opus", "mp3"):
                br = min(320, item["bitrate"]) if c == "mp3" else item["bitrate"]
                audio_mb = br * duration / 8 / 1024
            elif c in ("flac", "alac"):
                audio_mb = (item["rate"] * min(24, item["depth"]) * _CHANNELS / 8
                            * 0.55 * duration / 1048576)
            else:
                audio_mb = (item["rate"] * item["depth"] * _CHANNELS / 8
                            * duration / 1048576)
            _, codec = _audio_encode_args(item)
        elif item["kind"] == "inst":
            meta = separate.load_meta(project) or {}
            audio_mb = int(meta.get("instrumental_size") or 0) / 1048576
            codec = "flac"
        else:
            a = info.get("audio") or {}
            bitrate_bps = int(a.get("bit_rate") or 0) or 320_000
            audio_mb = bitrate_bps / 8 * duration / 1048576
            codec = str(a.get("codec") or "")
        size = video_mb + audio_mb
        audio_path = audio_path_for(item, codec or "")
        side = bool(item.get("keep"))
        total += size + (audio_mb if side else 0)
        items.append({
            "kind": item["kind"],
            "label": item["label"],
            "keep": side,
            "format": item["format"],
            "import": item.get("import", ""),
            "path": item["path"],
            "filename": Path(item["path"]).name,
            "video_line": video_line,
            "video_size_mb": round(video_mb, 1),
            "mux_audio_size_mb": round(audio_mb, 1),
            "audio_path": str(audio_path) if side else "",
            "audio_filename": audio_path.name if side else "",
            "audio_size_mb": round(audio_mb, 1) if side else 0.0,
            "audio_line": audio_line,
            "size_mb": round(size + (audio_mb if side else 0), 1),
        })
    return {"duration_s": round(duration, 2),
            "items": items,
            "total_mb": round(total, 1),
            "cover_filename": f"{base_name(project, plan)} - 封面.jpg",
            "video_line": video_line if items else ""}


def estimate(project: dict, params: dict | None = None) -> dict:
    prev = preview(project, params)
    items = prev.get("items") or []
    info = media_info(project)
    return {"duration_s": prev.get("duration_s", 0),
            "width": info.get("width", 0), "height": info.get("height", 0),
            "fps": round(float(info.get("fps") or 0), 2),
            "audio": info.get("audio") or {},
            "files": items,
            "total_mb": prev.get("total_mb", 0)}


def source_audio_line(project: dict, kind: str, params: dict | None = None) -> str:
    """复制模式下左侧显示的源音轨格式。"""
    info = media_info(project)
    if not info:
        return "—"
    plan = _plan(params)
    item = {"kind": kind, "format": "copy"}
    return _audio_line(project, info, item, plan,
                       float(info.get("duration_s") or 0))


# ---------------------------------------------------------------- 压制
def encode(project: dict, workdir: Path, params: dict | None = None,
           progress=None, log=None, cancelled=None) -> dict:
    """跑完整 ⑥；返回 {"meta": ..., "files": [...], "audio_files": [...]}。"""
    progress = progress or (lambda pct, msg: None)
    log = log or (lambda line: None)
    cancelled = cancelled or (lambda: False)
    workdir = Path(workdir)

    plan = _plan(params)
    info = toolchain_info()
    if plan["encoder"] == "nvenc" and not info.get("nvenc_ok"):
        raise RenderError(info.get("reason") or "NVENC 不可用，请切换为 AMD AMF 或 CPU 软编")
    if plan["encoder"] == "amf":
        amf_encs = info.get("amf_encoders") or {}
        if not info.get("amf_ok"):
            raise RenderError("未检测到可用的 AMD AMF 硬件编码器：请确认 AMD 显卡/核显驱动已安装，或切换 NVENC / CPU 软编")
        if plan["codec"] not in amf_encs:
            supported = " / ".join(CODEC_NAMES[k] for k in amf_encs)
            raise RenderError(
                f"当前 AMD 显卡/核显不支持 {CODEC_NAMES[plan['codec']]} AMF 硬件编码"
                f"，可用：{supported}；请更换输出编码或使用 CPU 软编"
            )
        if plan["codec"] == "hevc" and plan["depth"] >= 10 and not info.get("amf_10bit_ok"):
            raise RenderError("当前 AMD 显卡/核显或驱动不支持 10-bit HEVC AMF，请将位深切换为 8 bit")
    if plan["encoder"] == "cpu" and not info.get("cpu_ok"):
        raise RenderError(info.get("reason") or "缺少 ffmpeg，无法进行 CPU 编码")
    if not (workdir / "main.ass").is_file():
        raise RenderError("还没有 ⑤ 的 main.ass：先把模板应用完")
    media = audio.project_media(project)
    if not media:
        raise RenderError("工程里没有视频/音频")

    outputs = planned_outputs(project, plan)
    if not outputs:
        raise RenderError("没有勾选任何音频轨，不会输出文件")
    need_inst = any(o["kind"] == "inst" and o["format"] != "import"
                    for o in outputs)
    for item in outputs:
        if item["format"] == "import":
            imp = item.get("import") or ""
            if not imp or not Path(imp).is_file():
                raise RenderError(f"导入的「{item['label']}」文件不存在：{imp or '未选择'}")
    instrumental = None
    if need_inst:
        sep_status = separate.status(project)
        if sep_status["state"] != "ready":
            raise RenderError("伴奏还没准备好：" +
                              (sep_status["reason"] or "人声分离未完成"))
        instrumental = Path(sep_status["instrumental"])

    enc_label = ENCODER_NAMES.get(plan["encoder"], "NVENC")
    log(f"准备：视频源 {media.name}")
    log("字幕：main.ass 已就绪")
    log(f"开始视频编码：{enc_label}・{CODEC_NAMES[plan['codec']]}・"
        f"{plan['rate_mode'].upper()}・{plan['bitrate']}kbps")
    tmp_video = workdir / _TMP_VIDEO
    _unlink(tmp_video)
    started = time.monotonic()

    progress(1, "准备编码")
    probe = _run_pipeline(project, workdir, plan, tmp_video, progress, log, cancelled)
    if cancelled():
        _unlink(tmp_video)
        raise Cancelled()
    log("视频编码完成")

    files = []
    audio_files = []
    try:
        n = max(1, len(outputs))
        for i, item in enumerate(outputs):
            if cancelled():
                raise Cancelled()
            if item["format"] == "import":
                src = Path(item["import"])
            else:
                src = media if item["kind"] == "orig" else instrumental
            log(f"音源：{Path(src).name}")
            pct0 = 80 + int(i * 5 / n)
            progress(pct0, f"混流{item['label']}")
            out = Path(item["path"])
            m = _mux(tmp_video, Path(src), out, item["label"], item, log)
            m.update({"kind": item["kind"], "label": item["label"],
                      "audio_format": item["format"],
                      "audio_depth": item["depth"],
                      "audio_rate": item["rate"]})
            files.append(m)
            log(f"视频混流完成：{out.name}")

            if cancelled():
                raise Cancelled()
            if item.get("keep"):
                codec_hint = ""
                if item["format"] == "import":
                    codec_hint = str(_probe_audio_file(item["import"]).get("codec") or "")
                elif item["kind"] == "orig":
                    codec_hint = str((probe.get("audio") or {}).get("codec") or "")
                else:
                    codec_hint = "flac"
                audio_out = audio_path_for(item, codec_hint)
                pct1 = 85 + int(i * 5 / n)
                progress(pct1, f"提取音轨{item['label']}")
                size = _extract_audio(Path(src), audio_out, item, log)
                audio_files.append({
                    "kind": item["kind"], "label": item["label"],
                    "path": str(audio_out), "size": size,
                    "format": item["format"], "codec": item["codec"],
                    "depth": item["depth"], "rate": item["rate"],
                })
                log(f"音轨输出完成：{audio_out.name}")
            else:
                log(f"不单独输出音轨：{item['label']}")
            progress(90 + int(i * 7 / n), f"完成{item['label']}")
    finally:
        _unlink(tmp_video)

    meta = {
        "encoder": plan["encoder"],
        "gpu_device": plan["gpu_device"],
        "codec": plan["codec"],
        "codec_name": CODEC_NAMES[plan["codec"]],
        "rate_mode": plan["rate_mode"],
        "bitrate": plan["bitrate"],
        "vbr_quality": plan["vbr_quality"],
        "preset": plan["preset"],
        "depth": plan["depth"],
        "decode": plan["decode"],
        "scale": plan["scale"],
        "burn": plan["burn"],
        "gop": plan["gop"],
        "custom": plan["custom"],
        "orig_keep": plan["orig_keep"],
        "inst_keep": plan["inst_keep"],
        "orig_format": plan["orig_format"],
        "inst_format": plan["inst_format"],
        "name": base_name(project, plan),
        "files": files,
        "audio_files": audio_files,
        "total_size": (sum(f["size"] for f in files)
                       + sum(f["size"] for f in audio_files)),
        "duration_s": round(float(probe.get("duration_s") or 0), 3),
        "elapsed_s": round(time.monotonic() - started, 1),
        "nvenc": info.get("version", ""),
        "created": time.time(),
    }
    if plan["export_cover"]:
        try:
            progress(98, "导出封面")
            cover = export_cover(project, base_name(project, plan))
            meta["cover"] = str(cover)
            log("封面已导出：" + cover.name)
        except RenderError as exc:
            log("封面导出失败：" + str(exc))
            meta["cover_error"] = str(exc)
    try:
        if settings.load_storage().get("auto_clean_after_render", True):
            cleaned = projects.cleanup_cache(project)
            freed = int(cleaned.get("freed_bytes") or 0)
            if freed > 0:
                log(f"已自动清理工程缓存，释放 {projects.format_bytes(freed)}")
    except Exception:  # noqa: BLE001
        pass
    progress(100, "完成")
    total_mb = meta["total_size"] / 1048576
    log(f"压制完成：{elapsed_text(meta['elapsed_s'])} · "
        f"视频 {len(files)} 个 / 音轨 {len(audio_files)} 个 · {total_mb:.1f}MB")
    return {"meta": meta, "files": files, "audio_files": audio_files}


def elapsed_text(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 60:
        return f"{seconds // 60}分{seconds % 60:02d}秒"
    return f"{seconds}秒"


def export_cover(project: dict, name: str | None = None) -> Path:
    """导出封面：优先复制工程里的 cover.jpg，没有就从视频第 2 秒抓一帧。"""
    d = projects.project_dir(project)
    base = _safe_name(name or base_name(project))
    target = d / f"{base} - 封面.jpg"
    cover = d / "cover.jpg"
    if cover.is_file():
        try:
            if cover.resolve() != target.resolve():
                shutil.copyfile(cover, target)
            return target
        except OSError as exc:
            raise RenderError(f"复制封面失败：{exc}") from None
    ffmpeg = shutil.which("ffmpeg")
    media = audio.project_media(project)
    if not ffmpeg or not media:
        raise RenderError("没有封面，也找不到视频或 ffmpeg")
    for ss in ("2", "0"):
        try:
            proc = subprocess.run(
                [ffmpeg, "-v", "error", "-y", "-ss", ss, "-i", str(media),
                 "-frames:v", "1", "-q:v", "2", str(target)],
                capture_output=True, timeout=120, creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RenderError(f"抓取封面失败：{exc}") from None
        if proc.returncode == 0 and target.is_file():
            return target
    raise RenderError("抓取封面失败")
