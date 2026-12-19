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
ANIMATION_TAIL_MS = 150
ANIMATION_MIN_DURATION_MS = 5000
ANIMATION_ADVANCE_MS = 600
ANIMATION_EXTEND_MS = 200
ANIMATION_SEP_MS = 10 ** 9
ANIMATION_SWEEP_TARGET_MS = 1400
ANIMATION_SWEEP_BUDGET_MS = 4900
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


def _animation_unit_k_cs(longest_units: int, total_units: int = 0) -> int:
    """所有正文单元共用的 k 时长（厘秒），让最长行匀速扫色落在目标时长附近。"""
    target = ANIMATION_SWEEP_TARGET_MS / (10.0 * max(1, int(longest_units)))
    k_cs = max(3, min(150, int(round(target))))
    if total_units > 0:
        # 4 句扫色的总时长 = total_units * k_cs * 10ms；很短的自定义文本
        # 也不要把预览拖到 6 秒以外。
        budget = ANIMATION_SWEEP_BUDGET_MS // (10 * int(total_units))
        k_cs = min(k_cs, max(3, budget))
    return k_cs


def _animation_units(pairs: list[tuple[str, str]], unit_ms: int, actor: str) -> list[dict]:
    """生成预览源时间轴的 units；dur 与 line.start/end 同为毫秒。"""
    return [{"base": base, "furi": furi, "dur": int(unit_ms), "actor": actor}
            for base, furi in pairs]


def _animation_karaoke_project(project: dict) -> dict:
    """给 template.karaoke_rows 用的副本：把 ms 的 dur 换成 ASS \\k 的厘秒。

    时间轴项目数据里 dur 与 start/end 同用毫秒；但 template.karaoke_rows
    会把 units[].dur 原样写进 \\k，因此这里显式换算，避免 10 倍扫色偏差。
    """
    out = copy.deepcopy(project)
    pages = ((out.get("artifacts") or {}).get("align") or {}).get("pages") or []
    for page in pages:
        for line in page.get("lines") or []:
            for unit in line.get("units") or []:
                unit["dur"] = max(0, int(round(float(unit.get("dur", 0)) / 10.0)))
    return out


def animation_params(style: dict | None, *, show_translation: bool = True,
                     advance_ms: int = ANIMATION_ADVANCE_MS) -> dict:
    """为动态预览生成 1080p 基准的真实模板参数（不污染用户设置）。"""
    style_values = copy.deepcopy(style or {})
    params = {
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
        "template_style": style_values,
    }
    # _merge 的 furigana_offset 是独立于 template_style 的顶层覆盖项；必须把
    # 当前编辑值同步过来，否则未保存的设置会把预览注音高度拉回旧值。
    if "furigana_offset" in style_values:
        params["furigana_offset"] = style_values["furigana_offset"]
    return params


def build_animation_timeline(style: dict | None = None, *,
                             show_translation: bool = True,
                             multi_singer: bool = True,
                             preview_texts: dict | None = None) -> dict:
    """构造 K1→K2→K1→K2 四句连续歌词的双层交错时间轴（纯函数）。

    4 句源歌词首尾相接、互不重叠；入场提前量完全交给 timing.interleave
    的 advance 生成：K1 扫色时 K2 已在下方淡入等待；K1 扫完后 K2 开始
    扫色，同时 K1 同层事件在上句结束点刷新为下一句 K1；K2 扫完后新 K1
    开唱，K2 同层事件刷新为下一句 K2。默认文本每句约 1.05–1.4 秒。

    返回的 project 中 units[].dur 与 line.start/end 同为毫秒；真正交给
    template.karaoke_rows 时使用 render_project（已换算为 ASS \\k 厘秒）。
    """
    texts = normalize_preview_texts(preview_texts)
    actor = "星乃;月音" if multi_singer else "星乃"
    # 空主词用半角空格占位，保持歌词行/翻译行对齐，不显示任何可见字。
    line1_text = texts["line1_main"] or " "
    line2_text = texts["line2_main"] or " "
    trans1 = texts["line1_translation"]
    trans2 = texts["line2_translation"]
    pair_sets = [_animation_unit_pairs(t) for t in (
        line1_text, line2_text, line1_text, line2_text)]
    source_texts = [line1_text, line2_text, line1_text, line2_text]
    source_trans = [trans1, trans2, trans1, trans2]
    k_cs = _animation_unit_k_cs(
        max(len(p) for p in pair_sets),
        sum(len(p) for p in pair_sets))
    unit_ms = k_cs * 10
    # 源歌词的 4 句按时间首尾相接（无扫色重叠）。第一句 start=advance，
    # 这样 timing.interleave 会自动把第一句事件移到 0ms 作为入场预卷。
    starts: list[int] = []
    ends: list[int] = []
    cursor = ANIMATION_ADVANCE_MS
    for pairs in pair_sets:
        starts.append(cursor)
        cursor += len(pairs) * unit_ms
        ends.append(cursor)
    lines = [
        {"text": source_texts[i], "plain": source_texts[i],
         "start": starts[i], "end": ends[i], "actor": actor,
         "translation_actors": [actor] * len(source_trans[i]),
         "units": _animation_units(pair_sets[i], unit_ms, actor)}
        for i in range(4)
    ]
    project = {
        "id": "tpl_style_preview",
        "meta": {"title": "模板参数动态预览", "artist": "示例"},
        "lyrics": {"pages": [{
            "name": "主词",
            "original": "\n".join(source_texts),
            "translation": ("\n".join(source_trans) if show_translation else ""),
        }]},
        "artifacts": {"align": {"pages": [{"name": "主词", "lines": lines}]}},
        "singers": [
            {"name": "星乃", "aliases": [], "primary": "&H00FF8040&"},
            {"name": "月音", "aliases": [], "primary": "&H0040A0FF&"},
        ],
        "theme": {},
        "page_style_groups": {},
    }
    # karaoke_rows 把 dur 原样写进 \k，需先把公开的 ms 换算为厘秒。
    render_project = _animation_karaoke_project(project)
    artifact = render_project["artifacts"]["align"]
    trans_map = {(0, i): (source_trans[i] if show_translation else "")
                 for i in range(4)}
    rows = template.karaoke_rows(artifact, trans_map)
    converted, _intros = timing.interleave(
        rows, ["K1", "K2"], advance=ANIMATION_ADVANCE_MS,
        extend=ANIMATION_EXTEND_MS, sep=ANIMATION_SEP_MS, countdown=False)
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
    phases = [
        {"index": i, "style": str(converted[i]["style"]),
         "text": source_texts[i],
         "line_start": starts[i], "line_end": ends[i],
         "event_start": int(converted[i]["start"]),
         "event_end": int(converted[i]["end"]),
         "sweep_start": starts[i], "sweep_end": ends[i]}
        for i in range(4)
    ]
    # 翻译模板的逐字事件会比源行多走一段（每字 30ms），预留该尾巴。
    timeline_end = int(converted[-1]["end"])
    if show_translation:
        timeline_end = max(
            [timeline_end]
            + [int(row["end"]) + len(source_trans[i])
               * ANIMATION_TRANSLATION_SPEED * 10
               for i, row in enumerate(converted) if source_trans[i]])
    duration_ms = max(ANIMATION_MIN_DURATION_MS, timeline_end + ANIMATION_TAIL_MS)
    frames = max(2, int(math.ceil(duration_ms * ANIMATION_FPS / 1000.0 - 1e-9)))
    duration_ms = int(round(frames * 1000.0 / ANIMATION_FPS))
    return {
        "project": project,
        "render_project": render_project,
        "lines": lines,
        "params": animation_params(
            style, show_translation=show_translation,
            advance_ms=ANIMATION_ADVANCE_MS),
        "events": main_events + trans_events,
        "main_events": main_events,
        "translation_events": trans_events,
        "phases": phases,
        "k_cs": k_cs,
        "unit_ms": unit_ms,
        "advance_ms": ANIMATION_ADVANCE_MS,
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
            built["render_project"], td, built["params"],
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
            "unit_ms", "advance_ms", "phases")},
        "video": str(video_path),
        "warnings": warnings,
    }
