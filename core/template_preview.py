"""模板观感参数编辑器用的固定 1080p 合成预览。

不接触真实工程数据：用两条合成歌词走一遍真实的
template.apply_project（aegisub-cli Karaoke Templater → main.ass）→
template.preview_frame（ffmpeg/libass），再显示成一张图。
"""
from __future__ import annotations

from pathlib import Path

from . import projects, template


PREVIEW_PLAY_RES = [1920, 1080]
PREVIEW_AT_MS = 900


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


def render_preview(workdir, style: dict | None = None, *,
                   show_translation: bool = True,
                   multi_singer: bool = True) -> Path:
    """在 workdir 中生成并返回一张 1280×720 的 PNG/JPEG 预览图。"""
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
        return template.preview_frame(project, td, PREVIEW_AT_MS)
    finally:
        projects.PROJECTS = old_projects
