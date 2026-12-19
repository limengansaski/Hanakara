"""模板观感参数编辑器用的固定 1080p 合成预览。

不接触真实工程数据：用两条合成歌词走一遍真实的
template.apply_project（aegisub-cli Karaoke Templater → main.ass）→
template.preview_frame（ffmpeg/libass），再显示成一张图。
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from . import assfile, projects, template


PREVIEW_PLAY_RES = [1920, 1080]
PREVIEW_AT_MS = 900
# 预览背景：深灰（原先的 #202020）、纯黑、浅灰，便于检查白描边/投影/外发光。
PREVIEW_BACKGROUNDS = {"深灰": "202020", "纯黑": "000000", "浅灰": "E9ECF1"}
PREVIEW_BACKGROUND_DEFAULT = "深灰"


def sample_project(*, show_translation: bool = True,
                   multi_singer: bool = True) -> dict:
    """两行同时显示：上行短行临近唱完（overlay/view），下行长行仍未唱完（base）。

    multi_singer=True 时每个音节都绑定「星乃;月音」两种歌手色，grad_color 会
    作横向插值；False 时只绑定星乃，得到单歌手纯色。两行均带注音。
    """
    actor = "星乃;月音" if multi_singer else "星乃"
    lines = [
        {"text": "星の空", "plain": "星の空", "start": 0, "end": 1300,
         "actor": actor, "units": [
             {"base": "星", "furi": "ほし", "dur": 500, "actor": actor},
             {"base": "の", "furi": "", "dur": 300, "actor": actor},
             {"base": "空", "furi": "そら", "dur": 500, "actor": actor},
         ]},
        {"text": "君を呼ぶ", "plain": "君を呼ぶ", "start": 0, "end": 8000,
         "actor": actor, "units": [
             {"base": "君", "furi": "きみ", "dur": 2500, "actor": actor},
             {"base": "を", "furi": "", "dur": 1500, "actor": actor},
             {"base": "呼", "furi": "よ", "dur": 2000, "actor": actor},
             {"base": "ぶ", "furi": "", "dur": 2000, "actor": actor},
         ]},
    ]
    return {
        "id": "tpl_style_preview",
        "meta": {"title": "模板参数预览", "artist": "示例"},
        "lyrics": {"pages": [{
            "name": "主词",
            "original": "星の空\n君を呼ぶ",
            "translation": ("星辰之空\n呼唤你" if show_translation else ""),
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
                   background: str = PREVIEW_BACKGROUND_DEFAULT) -> Path:
    """在 workdir 中生成并返回一张 1280×720 的 JPEG 预览图。"""
    td = Path(workdir)
    td.mkdir(parents=True, exist_ok=True)
    project = sample_project(show_translation=show_translation,
                             multi_singer=multi_singer)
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
