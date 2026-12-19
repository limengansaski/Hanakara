"""模板观感参数编辑器用的 1080p 基准动态预览。

不接触真实工程数据：用两条合成歌词走一遍真实的
template.apply_project（aegisub-cli Karaoke Templater → main.ass）→
ffmpeg/libass 并行分片，生成 K1/K2 交错、可循环播放的动态 MP4。
旧的 render_preview 静态截图接口保留给兼容调用与回归测试。
"""
from __future__ import annotations

import copy
import math
import re
import shutil
import subprocess
from pathlib import Path

from . import assfile, projects, template, timing
from . import preview_encode as preview_encode_core


PREVIEW_PLAY_RES = [1920, 1080]
PREVIEW_AT_MS = 900
# 预览背景：深灰（中深灰，明显区别于纯黑）、纯黑、浅灰。
DEFAULT_PREVIEW_TEXTS = {
    "line1_main": "星の空",
    "line1_translation": "星辰之空",
    "line2_main": "君を呼ぶ",
    "line2_translation": "呼唤你",
}
PREVIEW_BACKGROUNDS = {"深灰": "4A4F57", "纯黑": "000000", "浅灰": "E5E8EE"}
PREVIEW_BACKGROUND_DEFAULT = "深灰"


_DEFAULT_FURI_UNITS = {
    "星の空": [("星", "ほし", 500), ("の", "", 300), ("空", "そら", 500)],
    "君を呼ぶ": [("君", "きみ", 2500), ("を", "", 1500),
                 ("呼", "よ", 2000), ("ぶ", "", 2000)],
}


def normalize_preview_texts(preview_texts: dict | None = None) -> dict:
    """补齐四行预览文本的默认值；去掉换行（四个输入框均为单行）。"""
    out = dict(DEFAULT_PREVIEW_TEXTS)
    if isinstance(preview_texts, dict):
        for key in out:
            if key in preview_texts:
                out[key] = str(preview_texts.get(key) or "").replace("\r", " ").replace("\n", " ").strip()
    return out


def _preview_units(text: str, total_ms: int, actor: str) -> list[dict]:
    """有原内置测试文本时沿用其假名；自定义文本按字符均分时长、不带假名。"""
    preset = _DEFAULT_FURI_UNITS.get(text)
    if preset:
        return [{"base": b, "furi": f, "dur": d, "actor": actor}
                for b, f, d in preset]
    body = text if text else " "
    chars = list(body)
    n = max(1, len(chars))
    base, rem = divmod(int(total_ms), n)
    return [{"base": ch, "furi": "",
             "dur": max(1, base + (1 if i < rem else 0)), "actor": actor}
            for i, ch in enumerate(chars)]


def sample_project(*, show_translation: bool = True,
                   multi_singer: bool = True,
                   preview_texts: dict | None = None) -> dict:
    """两行同时显示：上行短行临近唱完，下行长行仍未唱完。

    multi_singer=True 时每个音节都绑定「星乃;月音」两种歌手色；并给翻译行
    逐字写入同样的 translation_actors，避免行 actor 被规范为空时翻译落入单色。
    preview_texts 可覆盖四行预览文本，不影响任何工程数据。
    """
    texts = normalize_preview_texts(preview_texts)
    actor = "星乃;月音" if multi_singer else "星乃"
    line1_text = texts["line1_main"]
    line2_text = texts["line2_main"]
    trans1 = texts["line1_translation"]
    trans2 = texts["line2_translation"]
    lines = [
        {"text": line1_text, "plain": line1_text, "start": 0, "end": 1300,
         "actor": actor, "translation_actors": [actor] * len(trans1),
         "units": _preview_units(line1_text, 1300, actor)},
        {"text": line2_text, "plain": line2_text, "start": 0, "end": 8000,
         "actor": actor, "translation_actors": [actor] * len(trans2),
         "units": _preview_units(line2_text, 8000, actor)},
    ]
    return {
        "id": "tpl_style_preview",
        "meta": {"title": "模板参数预览", "artist": "示例"},
        "lyrics": {"pages": [{
            "name": "主词",
            "original": line1_text + "\n" + line2_text,
            "translation": ((trans1 + "\n" + trans2) if show_translation else ""),
        }]},
        "artifacts": {"align": {"pages": [{"name": "主词", "lines": lines}]}},
        "singers": [
            {"name": "星乃", "aliases": [], "primary": "&H00FF8040&"},
            {"name": "月音", "aliases": [], "primary": "&H0040A0FF&"},
        ],
        "theme": {},
        "page_style_groups": {},
    }

def preview_params(style: dict | None, *, show_translation: bool = True) -> dict:
    """强制 PlayRes 基准 1920×1080；advance=0 让两行同时起唱，extend 小一点。"""
    return {
        "play_res": list(PREVIEW_PLAY_RES),
        "advance": 0,
        "extend": 200,
        "sep": 4000,
        "countdown": False,
        "sweep": False,
        "translation": {
            "enabled": bool(show_translation),
            "auto": bool(show_translation),
            "speed": 3,
        },
        "template_style": style or {},
    }


def _background_hex(background: str) -> str:
    raw = str(background or PREVIEW_BACKGROUND_DEFAULT).strip()
    raw = PREVIEW_BACKGROUNDS.get(raw, raw).lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    raw = raw.lstrip("#")
    if not re.fullmatch(r"[0-9a-f]{6}", raw):
        return PREVIEW_BACKGROUNDS[PREVIEW_BACKGROUND_DEFAULT].lower()
    return raw


def _render_frame(project: dict, workdir: Path, at_ms: int, background: str) -> Path:
    """仿 template.preview_frame 的空白底帧渲染，但底色可切换。

    合成预览没有真实媒体，直接 ffmpeg lavfi color → libass 一帧。
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("PATH 里找不到 ffmpeg")
    ass = workdir / "main.ass"
    play_res = assfile.read_play_res(ass)
    escaped = (ass.name.replace("\\", r"\\").replace(":", r"\:")
               .replace("'", r"\'").replace("[", r"\[")
               .replace("]", r"\]").replace(",", r"\,")
               .replace(";", r"\;"))
    sub_vf = (f"subtitles={escaped}:original_size={play_res[0]}x{play_res[1]}"
              if play_res is not None else f"subtitles={escaped}")
    sec = (max(0, int(at_ms)) + 200) / 1000.0
    out = workdir / "preview.jpg"
    hex_color = _background_hex(background)
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi",
           "-i", f"color=c=0x{hex_color}:s=1920x1080:d={sec + 2:.3f}",
           "-ss", f"{sec:.3f}", "-vf", sub_vf, "-frames:v", "1",
           "-s", "1280x720", "-q:v", "3", str(out)]
    try:
        proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True,
                              timeout=600, creationflags=getattr(template, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"ffmpeg 预览失败：{exc}") from None
    if proc.returncode != 0 or not out.is_file():
        err = template._decode(proc.stderr).strip().splitlines()
        raise RuntimeError("ffmpeg 预览失败：" + (err[-1] if err else "未知错误"))
    return out


def render_preview(workdir, style: dict | None = None, *,
                   show_translation: bool = True,
                   multi_singer: bool = True,
                   background: str = PREVIEW_BACKGROUND_DEFAULT,
                   preview_texts: dict | None = None) -> Path:
    """在 workdir 中生成并返回一张 1280×720 的 JPEG 预览图。"""
    td = Path(workdir)
    td.mkdir(parents=True, exist_ok=True)
    project = sample_project(show_translation=show_translation,
                             multi_singer=multi_singer,
                             preview_texts=preview_texts)
    params = preview_params(style, show_translation=show_translation)
    # 预览用合成 project id；把 projects.PROJECTS 指到本次临时目录，绝不在真实
    # data/projects 里创建 work 目录。
    old_projects = projects.PROJECTS
    projects.PROJECTS = td / "preview_projects"
    try:
        template.apply_project(project, td, params)
        return _render_frame(project, td, PREVIEW_AT_MS, background)
    finally:
        projects.PROJECTS = old_projects


# ------------------------------------------------------------ 动态循环预览
ANIMATION_WIDTH = 960
ANIMATION_HEIGHT = 540
ANIMATION_FPS = 30
ANIMATION_PARTS = 4
ANIMATION_TAIL_MS = 300
ANIMATION_MIN_DURATION_MS = 4300
ANIMATION_K1_LEAD_MS = 1100
ANIMATION_EXTEND_MS = 200
ANIMATION_SEP_MS = 10 ** 9
ANIMATION_SWEEP_TARGET_MS = 2000
ANIMATION_OVERLAP_RATIO = 0.40
ANIMATION_TRANSLATION_SPEED = 3
# 只预览模板参数，不读取用户当前工程的轨道绑定/样式组。
ANIMATION_PREVIEW_BINDINGS = {
    "主词": {
        "mode": "dual",
        "styles": ["K1", "K2"],
        "no_trans_styles": [],
        "trans_styles": ["K1翻译", "K2翻译"],
        "countdown": False,
    },
}


def _animation_unit_pairs(text: str) -> list[tuple[str, str]]:
    """把预览文本拆成视觉单元；默认示例保留内置注音，自定义文本逐字拆分。"""
    preset = _DEFAULT_FURI_UNITS.get(text)
    if preset:
        return [(base, furi) for base, furi, _dur in preset]
    body = text if text else " "
    return [(char, "") for char in body]


def _animation_unit_k_cs(longest_units: int) -> int:
    """所有正文单元共用的 \\k 时长（厘秒），让长行匀速扫色也在目标时长附近。"""
    target = ANIMATION_SWEEP_TARGET_MS / (10.0 * max(1, int(longest_units)))
    return max(3, min(60, int(round(target))))


def _animation_units(pairs: list[tuple[str, str]], k_cs: int, actor: str) -> list[dict]:
    return [{"base": base, "furi": furi, "dur": int(k_cs), "actor": actor}
            for base, furi in pairs]


def animation_params(style: dict | None, *, show_translation: bool = True,
                     advance_ms: int = ANIMATION_K1_LEAD_MS) -> dict:
    """为动态预览生成 1080p 基准的真实模板参数（不污染用户设置）。"""
    return {
        "play_res": list(PREVIEW_PLAY_RES),
        "advance": int(advance_ms),
        "extend": ANIMATION_EXTEND_MS,
        "sep": ANIMATION_SEP_MS,
        "countdown": False,
        "sweep": True,
        "singer_color": True,
        "translation": {
            "enabled": bool(show_translation),
            "auto": bool(show_translation),
            "speed": ANIMATION_TRANSLATION_SPEED,
        },
        "template_style": copy.deepcopy(style or {}),
    }


def build_animation_timeline(style: dict | None = None, *,
                             show_translation: bool = True,
                             multi_singer: bool = True,
                             preview_texts: dict | None = None) -> dict:
    """构造 K1→K2 交错落词的纯合成时间轴（不启动 aegisub-cli/ffmpeg）。

    时间轴使用与成片相同的 timing.interleave：advance 把 K1 的 1.1s
    入场预卷放在 0ms，K2 事件在 K1 开始扫色时（1.1s）已淡入等待，其逐字
    \\k 则延后到 K1 扫到约 60% 时才开始，形成真实的交错与未唱 base 等待。
    """
    texts = normalize_preview_texts(preview_texts)
    actor = "星乃;月音" if multi_singer else "星乃"
    # 空主词用半角空格占位，保持歌词行/翻译行对齐，不显示任何可见字。
    line1_text = texts["line1_main"] or " "
    line2_text = texts["line2_main"] or " "
    trans1 = texts["line1_translation"]
    trans2 = texts["line2_translation"]
    pairs1 = _animation_unit_pairs(line1_text)
    pairs2 = _animation_unit_pairs(line2_text)
    k_cs = _animation_unit_k_cs(max(len(pairs1), len(pairs2), 1))
    unit_ms = k_cs * 10
    sweep1_ms = len(pairs1) * unit_ms
    sweep2_ms = len(pairs2) * unit_ms
    overlap_ms = max(10, int(round(sweep1_ms * ANIMATION_OVERLAP_RATIO)))
    k1_start = ANIMATION_K1_LEAD_MS
    k2_start = k1_start + sweep1_ms - overlap_ms
    units1 = _animation_units(pairs1, k_cs, actor)
    units2 = _animation_units(pairs2, k_cs, actor)
    lines = [
        {"text": line1_text, "plain": line1_text, "start": k1_start,
         "end": k1_start + sweep1_ms, "actor": actor,
         "translation_actors": [actor] * len(trans1), "units": units1},
        {"text": line2_text, "plain": line2_text, "start": k2_start,
         "end": k2_start + sweep2_ms, "actor": actor,
         "translation_actors": [actor] * len(trans2), "units": units2},
    ]
    project = {
        "id": "tpl_style_preview",
        "meta": {"title": "模板参数动态预览", "artist": "示例"},
        "lyrics": {"pages": [{
            "name": "主词",
            "original": line1_text + "\n" + line2_text,
            "translation": ((trans1 + "\n" + trans2) if show_translation else ""),
        }]},
        "artifacts": {"align": {"pages": [{"name": "主词", "lines": lines}]}},
        "singers": [
            {"name": "星乃", "aliases": [], "primary": "&H00FF8040&"},
            {"name": "月音", "aliases": [], "primary": "&H0040A0FF&"},
        ],
        "theme": {},
        "page_style_groups": {},
    }
    artifact = project["artifacts"]["align"]
    trans_map = {(0, 0): (trans1 if show_translation else ""),
                 (0, 1): (trans2 if show_translation else "")}
    rows = template.karaoke_rows(artifact, trans_map)
    converted, _intros = timing.interleave(
        rows, ["K1", "K2"], advance=k1_start, extend=ANIMATION_EXTEND_MS,
        sep=ANIMATION_SEP_MS, countdown=False)
    for row in converted:
        row["trans_style"] = ("K1翻译" if row.get("style") == "K1" else "K2翻译")
    main_events = [
        assfile.Event(
            layer=0, start=int(row["start"]), end=int(row["end"]),
            style=str(row["style"]), name=str(row.get("actor") or ""),
            effect="karaoke", text=str(row["text"]), comment=False)
        for row in converted
    ]
    trans_events = (template._translation_source_from_rows(
        converted, ANIMATION_TRANSLATION_SPEED) if show_translation else [])
    phases = {
        "K1": {"style": "K1", "event_start": int(converted[0]["start"]),
               "sweep_start": k1_start, "sweep_end": k1_start + sweep1_ms,
               "event_end": int(converted[0]["end"])},
        "K2": {"style": "K2", "event_start": int(converted[1]["start"]),
               "sweep_start": k2_start, "sweep_end": k2_start + sweep2_ms,
               "event_end": int(converted[1]["end"])},
    }
    # 翻译模板的逐字事件会比源行多走一段（每字 30ms），预留该尾巴。
    timeline_end = int(converted[-1]["end"])
    if show_translation:
        timeline_end = max(timeline_end,
                           int(converted[0]["end"]) + len(trans1) * ANIMATION_TRANSLATION_SPEED * 10,
                           int(converted[1]["end"]) + len(trans2) * ANIMATION_TRANSLATION_SPEED * 10)
    duration_ms = max(ANIMATION_MIN_DURATION_MS, timeline_end + ANIMATION_TAIL_MS)
    frames = max(2, int(math.ceil(duration_ms * ANIMATION_FPS / 1000.0 - 1e-9)))
    duration_ms = int(round(frames * 1000.0 / ANIMATION_FPS))
    return {
        "project": project,
        "params": animation_params(
            style, show_translation=show_translation, advance_ms=k1_start),
        "events": main_events + trans_events,
        "main_events": main_events,
        "translation_events": trans_events,
        "phases": phases,
        "k_cs": k_cs,
        "unit_ms": unit_ms,
        "overlap_ms": overlap_ms,
        "duration_ms": duration_ms,
        "frames": frames,
        "fps": ANIMATION_FPS,
        "width": ANIMATION_WIDTH,
        "height": ANIMATION_HEIGHT,
        "play_res": list(PREVIEW_PLAY_RES),
    }


def _escape_subtitles_name(name: str) -> str:
    return (str(name).replace("\\", r"\\").replace(":", r"\:")
            .replace("'", r"\'").replace("[", r"\[").replace("]", r"\]")
            .replace(",", r"\,").replace(";", r"\;"))


def _animation_filter(ass_name: str, start_frame: int, n_frames: int, *,
                      source_width: int, source_height: int,
                      width: int, height: int, fps: int) -> str:
    start = start_frame / float(fps)
    end = (start_frame + n_frames) / float(fps)
    return (f"trim=start={start:.6f}:end={end:.6f},"
            f"subtitles={_escape_subtitles_name(ass_name)}:"
            f"original_size={source_width}x{source_height},"
            "setpts=PTS-STARTPTS,"
            f"fps={fps},scale={width}:{height}:flags=lanczos")


def render_animation(workdir, style: dict | None = None, *,
                     show_translation: bool = True, multi_singer: bool = True,
                     background: str = PREVIEW_BACKGROUND_DEFAULT,
                     preview_texts: dict | None = None, encoder: str | None = None,
                     cancelled=None, proc_lock=None, procs=None) -> dict:
    """用 aegisub-cli 展开当前模板参数，再用 libass 并行分片渲染循环 MP4。"""
    td = Path(workdir)
    td.mkdir(parents=True, exist_ok=True)
    built = build_animation_timeline(
        style, show_translation=show_translation, multi_singer=multi_singer,
        preview_texts=preview_texts)
    is_cancelled = cancelled or (lambda: False)
    if is_cancelled():
        raise template.Cancelled()
    old_projects = projects.PROJECTS
    projects.PROJECTS = td / "preview_projects"
    try:
        template.apply_project(
            built["project"], td, built["params"],
            cancelled=is_cancelled, bindings=ANIMATION_PREVIEW_BINDINGS)
    finally:
        projects.PROJECTS = old_projects
    if is_cancelled():
        raise template.Cancelled()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("PATH 里找不到 ffmpeg")
    video_path = td / "preview.mp4"
    source_w, source_h = built["play_res"]
    fps = built["fps"]
    warnings: list[str] = []
    encoder_name = str(encoder or preview_encode_core.preview_encoder())
    bg_hex = _background_hex(background)

    def _filter_for_chunk(chunk_start: int, chunk_frames: int) -> str:
        return _animation_filter(
            "main.ass", chunk_start, chunk_frames,
            source_width=source_w, source_height=source_h,
            width=built["width"], height=built["height"], fps=fps)

    def _attempt(name: str) -> bool:
        return preview_encode_core.encode_preview_chunks(
            ffmpeg, td, 0, built["frames"], video_path, name,
            source_width=source_w, source_height=source_h, fps=fps,
            filter_for_chunk=_filter_for_chunk, background="0x" + bg_hex,
            parts=ANIMATION_PARTS, cancelled=is_cancelled,
            proc_lock=proc_lock, procs=procs)

    def _fallback(name: str) -> None:
        warnings.append(
            preview_encode_core.ENCODER_LABELS.get(name, name.upper())
            + " 编码失败，已回退 CPU")

    encoded = preview_encode_core.run_preview_encoders(
        encoder_name, _attempt, cancelled=is_cancelled, fallback=_fallback)
    if is_cancelled():
        raise template.Cancelled()
    if not encoded or not video_path.is_file() or video_path.stat().st_size <= 0:
        suffix = "；" + "；".join(dict.fromkeys(warnings)) if warnings else ""
        raise RuntimeError("ffmpeg 动态预览渲染失败" + suffix)
    return {
        **{key: built[key] for key in (
            "duration_ms", "frames", "fps", "width", "height", "k_cs",
            "phases", "unit_ms", "overlap_ms")},
        "video": str(video_path),
        "warnings": warnings,
    }
