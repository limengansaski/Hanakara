"""项目仓库：一个项目 = 一个时间戳文件夹 + project.json，真实名字存在里面。

目录名只用时间戳，避免歌名里的空格、斜杠、emoji 进路径；
project.json 就是「映射表」的真相，index.json 只是给人看的缓存。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import aspect, storage
from .pipeline import ensure_stages, new_project

PROJECTS = storage.DATA / "projects"
INDEX = PROJECTS / "index.json"

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".wmv", ".m4v"}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"}


def _dir(pid: str) -> Path:
    return PROJECTS / pid


def new_id() -> str:
    base = time.strftime("%Y%m%d_%H%M%S")
    pid, n = base, 1
    while _dir(pid).exists():
        n += 1
        pid = f"{base}_{n}"
    return pid


def create(title: str, artist: str, source: dict, album: str = "") -> dict:
    pid = new_id()
    d = _dir(pid)
    (d / "work").mkdir(parents=True, exist_ok=True)

    p = new_project(title=title or "未命名", artist=artist or "", album=album or "")
    p["schema"] = 3
    p["id"] = pid
    p["created"] = time.time()
    p["updated"] = time.time()
    p["cover"] = None
    p["source"] = source
    p["lyrics"]["pages"] = [{"name": "主词", "original": "",
                             "translation": "", "combined": ""}]
    save(p)
    return p


def save(project: dict) -> None:
    pid = project.get("id")
    if not pid:
        return
    d = _dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    project["updated"] = time.time()
    tmp = d / "project.json.tmp"
    tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(d / "project.json")
    _write_index()


def load(pid: str) -> dict | None:
    f = _dir(pid) / "project.json"
    if not f.is_file():
        return None
    try:
        project = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(project, dict):
        return None
    project = ensure_stages(project)
    lyrics = project.get("lyrics")
    if isinstance(lyrics, dict) and "raw" not in lyrics:
        pages = lyrics.get("pages") or []
        first = pages[0] if pages and isinstance(pages[0], dict) else {}
        lyrics["raw"] = str(first.get("original") or first.get("text") or "")
    return project


def workdir(project: dict) -> Path:
    d = _dir(project["id"]) / "work"
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_dir(project: dict) -> Path:
    return _dir(project["id"])


def copy_media(project: dict, src_path, progress=None) -> str:
    """把本地视频/音频复制进项目文件夹，source 里记相对文件名。

    后续播放、抽帧、波形都只用项目内的副本，原文件删了/移走也不影响项目。
    大文件按 4 MB 分块复制，progress(done, total) 可用于界面进度。
    """
    src = Path(src_path)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    suffix = src.suffix.lower()
    role = "audio" if suffix in AUDIO_EXTS else "video"
    d = project_dir(project)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{role}{suffix}"
    try:
        if src.resolve() == dest.resolve():
            project.setdefault("source", {})[role] = dest.name
            return dest.name
    except OSError:
        pass

    total = max(1, src.stat().st_size)
    done = 0
    tmp = dest.with_name(dest.name + ".part")
    try:
        with src.open("rb") as fi, tmp.open("wb") as fo:
            while True:
                chunk = fi.read(4 * 1024 * 1024)
                if not chunk:
                    break
                fo.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
        tmp.replace(dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    project.setdefault("source", {})[role] = dest.name
    return dest.name


def ensure_project_video_aspect(project: dict, progress=None, cancelled=None,
                                   log=None) -> dict | None:
    """把 project.source.video 指向的视频适配成 16:9 画布；成功后就地更新 source。

    已经是 16:9（且方形像素）时直接返回 unchanged，不重编码。
    失败时写入 source['aspect'] 的 failed 状态并返回结果，原视频继续可用。
    """
    source = project.setdefault("source", {})
    name = str(source.get("video") or "")
    if not name:
        return None
    d = project_dir(project)
    media = Path(name)
    media = media if media.is_absolute() else d / media
    if not media.is_file():
        return None
    try:
        result = aspect.ensure_16x9(media, progress=progress,
                                    cancelled=cancelled, log=log)
    except aspect.AspectCancelled:
        raise
    except Exception as exc:  # noqa: BLE001
        source["aspect"] = {"status": "failed", "error": str(exc)}
        if log is not None:
            log(f"16:9 画布适配失败，已回退原视频：{exc}")
        return {"status": "failed", "error": str(exc), "path": str(media)}
    prior = source.get("aspect") if isinstance(source.get("aspect"), dict) else {}
    if not (result["status"] == "unchanged" and prior.get("status") == "adapted"):
        source["aspect"] = {"status": result["status"], "plan": result["plan"]}
    if result["status"] == "adapted":
        new_path = Path(result["path"])
        source.setdefault("original_video", media.name)
        try:
            source["video"] = new_path.relative_to(d).as_posix()
        except ValueError:
            source["video"] = str(new_path)
        source["aspect"]["file"] = new_path.name
    return result


def ensure_local_media(project: dict, progress=None) -> bool:
    """打开只记了外部路径的旧项目时补一次复制；已有项目内副本则走画布适配。"""
    source = project.get("source") or {}
    if source.get("kind") != "local":
        return False
    d = project_dir(project)
    local_ok = False
    for key in ("video", "audio"):
        value = source.get(key)
        if not value:
            continue
        p = Path(value)
        p = p if p.is_absolute() else d / p
        if p.is_file() and p.parent == d:
            local_ok = True
            break
    if local_ok:
        try:
            res = ensure_project_video_aspect(project)
        except aspect.AspectCancelled:
            res = None
        if res and res.get("status") == "adapted":
            save(project)
        return False
    src = source.get("path")
    if not src or not Path(src).is_file():
        return False
    copy_media(project, src, progress)
    ensure_project_video_aspect(project)
    source["status"] = "ready"
    save(project)
    return True


def delete(pid: str) -> None:
    import shutil
    pid_str = str(pid or "")
    if not pid_str or pid_str in (".", "..") or Path(pid_str).name != pid_str:
        raise ValueError(f"invalid project id: {pid!r}")
    target = _dir(pid_str).resolve()
    if target.parent != PROJECTS.resolve():
        raise ValueError(f"invalid project id: {pid!r}")
    shutil.rmtree(target, ignore_errors=True)
    _write_index()


def list_projects() -> list[dict]:
    PROJECTS.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    for d in PROJECTS.iterdir():
        if not d.is_dir():
            continue
        f = d / "project.json"
        if not f.is_file():
            continue
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(p, dict):
            continue
        meta = p.get("meta", {})
        cover = p.get("cover")
        if cover:
            cp = Path(cover)
            if not cp.is_absolute():
                cp = d / cp
            cover = str(cp) if cp.is_file() else None
        items.append({
            "id": p.get("id", d.name),
            "title": meta.get("title") or "未命名",
            "artist": meta.get("artist") or "",
            "created": p.get("created") or 0,
            "updated": p.get("updated") or 0,
            "cover": cover,
            "dir": str(d),
        })
    items.sort(key=lambda x: x["updated"] or 0, reverse=True)
    return items


def _write_index() -> None:
    try:
        data = [{"id": i["id"], "title": i["title"], "artist": i["artist"],
                 "updated": i["updated"], "cover": i["cover"]}
                for i in list_projects()]
        PROJECTS.mkdir(parents=True, exist_ok=True)
        (PROJECTS / "index.json").write_text(
            json.dumps({"projects": data}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------ 存储统计与清理
def format_bytes(size: int) -> str:
    n = max(0, int(size or 0))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


def _resolve_project_id(project_or_id: dict | str) -> str:
    if isinstance(project_or_id, dict):
        return str(project_or_id.get("id") or "")
    return str(project_or_id or "")


def _safe_file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _cleanable_targets(pdir: Path) -> list[tuple[str, Path]]:
    """返回可安全清理且可按需重建的缓存条目 [(类别名, 路径), ...]。"""
    work = pdir / "work"
    return [
        ("对齐临时副本", work / "mili" / "project"),
        ("声学模型缓存", work / "mili" / "home" / "cache"),
        ("对齐临时音频", work / "mili" / "audio16k.wav"),
        ("对齐临时音频", work / "mili" / "audio16k.sig.json"),
        ("对齐临时音频", work / "mili" / "audio_vocals16k.wav"),
        ("对齐临时音频", work / "mili" / "audio_vocals16k.sig.json"),
        ("预览代理与缓存", work / "preview"),
        ("波形与 PCM 缓存", work / "pcm48.raw"),
        ("波形与 PCM 缓存", work / "pcm48.json"),
        ("波形与 PCM 缓存", work / "pcm48.wave.bin"),
        ("波形与 PCM 缓存", work / "pcm48.wave.json"),
        ("模板中间文件", work / "templated.ass"),
        ("模板中间文件", work / "merged.ass"),
        ("模板中间文件", work / "_singercolor_ascii.lua"),
    ]


def _source_media_names(pdir: Path) -> set[str]:
    names: set[str] = {"project.json", "project.json.tmp"}
    meta_path = pdir / "project.json"
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                source = data.get("source")
                if isinstance(source, dict):
                    for key in ("video", "audio", "original_video"):
                        val = str(source.get(key) or "").strip()
                        if val:
                            names.add(Path(val).name.lower())
                cover = str(data.get("cover") or "").strip()
                if cover:
                    names.add(Path(cover).name.lower())
        except (OSError, ValueError):
            pass
    return names


def storage_stats(project_or_id: dict | str) -> dict:
    """统计单个工程的磁盘占用：核心工程文件、可清理缓存、导出成品文件。"""
    pid = _resolve_project_id(project_or_id)
    pdir = _dir(pid)
    empty = {
        "id": pid,
        "dir": str(pdir),
        "total_bytes": 0,
        "core_bytes": 0,
        "cleanable_bytes": 0,
        "export_bytes": 0,
        "cleanable_breakdown": {},
        "cleanable_paths": [],
        "export_paths": [],
    }
    if not pid or not pdir.is_dir():
        return empty

    targets = _cleanable_targets(pdir)
    cleanable_dir_map: list[tuple[str, Path]] = []
    cleanable_file_map: dict[Path, str] = {}
    cleanable_paths: list[Path] = []
    export_paths: list[Path] = []
    for category, target in targets:
        if not target.exists():
            continue
        cleanable_paths.append(target)
        try:
            resolved = target.resolve()
        except OSError:
            resolved = target
        if target.is_dir():
            cleanable_dir_map.append((category, resolved))
        elif target.is_file():
            cleanable_file_map[resolved] = category

    source_names = _source_media_names(pdir)
    core_bytes = 0
    cleanable_bytes = 0
    export_bytes = 0
    breakdown: dict[str, int] = {}

    for entry in pdir.rglob("*"):
        if not entry.is_file():
            continue
        size = _safe_file_size(entry)
        try:
            resolved = entry.resolve()
        except OSError:
            resolved = entry

        matched_cat: str | None = cleanable_file_map.get(resolved)
        if matched_cat is None:
            for cat, dpath in cleanable_dir_map:
                if dpath in resolved.parents:
                    matched_cat = cat
                    break
        if matched_cat is not None:
            cleanable_bytes += size
            breakdown[matched_cat] = breakdown.get(matched_cat, 0) + size
            continue

        if entry.parent == pdir:
            lname = entry.name.lower()
            is_cover_core = (entry.stem.lower() == "cover" and entry.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"})
            is_video_core = (entry.stem.lower() == "video" and entry.suffix.lower() in VIDEO_EXTS)
            is_audio_core = (entry.stem.lower() == "audio" and entry.suffix.lower() in AUDIO_EXTS)
            if lname not in source_names and not is_cover_core and not is_video_core and not is_audio_core:
                export_bytes += size
                export_paths.append(entry)
                continue

        core_bytes += size

    return {
        "id": pid,
        "dir": str(pdir),
        "total_bytes": core_bytes + cleanable_bytes + export_bytes,
        "core_bytes": core_bytes,
        "cleanable_bytes": cleanable_bytes,
        "export_bytes": export_bytes,
        "cleanable_breakdown": breakdown,
        "cleanable_paths": cleanable_paths,
        "export_paths": export_paths,
    }


def cleanup_exports(project_or_id: dict | str) -> dict:
    """安全删除工程根目录下已导出的成品文件；跳过被占用文件。"""
    stats = storage_stats(project_or_id)
    freed = 0
    removed = 0
    failed = 0
    for target in stats.get("export_paths") or []:
        if not target.is_file():
            continue
        sz = _safe_file_size(target)
        try:
            target.unlink()
            freed += sz
            removed += 1
        except OSError:
            failed += 1
    return {"freed_bytes": freed, "removed_files": removed, "failed": failed}


def _find_first_size(directory: Path, stem: str, exts: set[str]) -> tuple[bool, int]:
    if not directory.is_dir():
        return False, 0
    for ext in exts:
        p = directory / f"{stem}{ext}"
        if p.is_file():
            return True, _safe_file_size(p)
    return False, 0


def project_summary(project_or_id: dict | str) -> dict:
    """汇总工程信息弹窗所需的全部状态字段与存储统计。"""
    import re

    pid = _resolve_project_id(project_or_id)
    pdir = _dir(pid)
    proj = project_or_id if isinstance(project_or_id, dict) and project_or_id.get("meta") else load(pid)
    if not isinstance(proj, dict):
        proj = {}

    meta = proj.get("meta") if isinstance(proj.get("meta"), dict) else {}
    source = proj.get("source") if isinstance(proj.get("source"), dict) else {}
    stages = proj.get("stages") if isinstance(proj.get("stages"), dict) else {}
    lyrics = proj.get("lyrics") if isinstance(proj.get("lyrics"), dict) else {}
    artifacts = proj.get("artifacts") if isinstance(proj.get("artifacts"), dict) else {}
    trans_cfg = proj.get("translation") if isinstance(proj.get("translation"), dict) else {}
    extras = proj.get("template_extras") if isinstance(proj.get("template_extras"), dict) else {}

    # 视频类型与地址
    kind = str(source.get("kind") or "local").strip().lower()
    url = str(source.get("url") or "").strip()
    if not url and kind in ("url", "youtube", "bilibili", "online", "web", "net"):
        url = str(source.get("path") or "").strip()
    if kind == "oneimage":
        video_type = "一图流"
    elif kind in ("url", "youtube", "bilibili", "online", "web", "net") or url.startswith(("http://", "https://")):
        video_type = "网络"
    else:
        video_type = "本地"

    # 视频状态与大小
    video_ready, video_bytes = False, 0
    vname = str(source.get("video") or "").strip()
    if vname:
        vp = Path(vname)
        vp = vp if vp.is_absolute() else pdir / vp
        if vp.is_file():
            video_ready = True
            video_bytes = _safe_file_size(vp)
    if not video_ready:
        video_ready, video_bytes = _find_first_size(pdir, "video", VIDEO_EXTS)
    if not video_ready and kind == "oneimage":
        video_ready, video_bytes = _find_first_size(pdir, "cover", {".jpg", ".jpeg", ".png", ".webp"})

    # 伴奏 / 人声状态
    audio_dir = pdir / "work" / "audio"
    inst_ready, inst_bytes = _find_first_size(audio_dir, "instrumental", AUDIO_EXTS)
    vocals_ready, vocals_bytes = _find_first_size(audio_dir, "vocals", AUDIO_EXTS)

    # 歌词行数与翻译就绪
    pages = lyrics.get("pages") if isinstance(lyrics.get("pages"), list) else []
    lyric_lines = 0
    trans_ready = False
    for pg in pages:
        if not isinstance(pg, dict):
            continue
        orig = str(pg.get("original") or pg.get("text") or "")
        lyric_lines += sum(1 for ln in orig.splitlines() if ln.strip())
        if str(pg.get("translation") or "").strip():
            trans_ready = True
    if lyric_lines == 0 and str(lyrics.get("raw") or "").strip():
        lyric_lines = sum(1 for ln in str(lyrics.get("raw") or "").splitlines() if ln.strip())

    # 注音数
    reading_art = artifacts.get("reading") if isinstance(artifacts.get("reading"), dict) else {}
    ruby_count = 0
    if "rubies" in reading_art:
        try:
            ruby_count = max(0, int(reading_art.get("rubies") or 0))
        except (TypeError, ValueError):
            ruby_count = 0
    if ruby_count == 0 and isinstance(reading_art.get("pages"), list):
        pat = re.compile(r"\{[^{}|]+\|[^{}|]+\}")
        for pg in reading_art["pages"]:
            txt = str(pg.get("text") or "") if isinstance(pg, dict) else ""
            ruby_count += len(pat.findall(txt))

    # 逐字歌词行数
    align_art = artifacts.get("align") if isinstance(artifacts.get("align"), dict) else {}
    karaoke_lines = 0
    if isinstance(align_art.get("pages"), list):
        for pg in align_art["pages"]:
            if not isinstance(pg, dict):
                continue
            for ln in pg.get("lines") or []:
                if not isinstance(ln, dict):
                    continue
                if ln.get("units"):
                    karaoke_lines += 1
                if str(ln.get("translation") or "").strip():
                    trans_ready = True

    # 模板状态与使用样式
    sub_art = artifacts.get("sub") if isinstance(artifacts.get("sub"), dict) else {}
    sub_params = sub_art.get("params") if isinstance(sub_art.get("params"), dict) else {}
    sub_trans = sub_art.get("translation") if isinstance(sub_art.get("translation"), dict) else {}
    tpl_cfg = proj.get("template") if isinstance(proj.get("template"), dict) else {}
    tpl_path = str(tpl_cfg.get("path") or sub_params.get("template") or "").strip()
    template_ready = bool(tpl_path and Path(tpl_path).is_file()) or (not tpl_path)
    sub_stage = stages.get("sub") if isinstance(stages.get("sub"), dict) else {}
    template_applied = bool((pdir / "work" / "main.ass").is_file() or sub_stage.get("status") == "done")

    trans_applied = bool(sub_trans.get("applied")) if sub_trans else bool(trans_cfg.get("enabled") and trans_cfg.get("applied"))

    # 样式列表：优先解析实际样式组映射后的样式名，回退到 project_styles 或数量
    template_styles: list[str] = []
    try:
        from . import settings as _settings
        groups = _settings.load_style_groups()
        psg = proj.get("page_style_groups") if isinstance(proj.get("page_style_groups"), dict) else {}
        seen_styles: set[str] = set()
        for idx, pg in enumerate(pages):
            if not isinstance(pg, dict):
                continue
            if not str(pg.get("original") or pg.get("text") or "").strip():
                continue
            pname = str(pg.get("name") or "").strip() or ("主词" if idx == 0 else "")
            gname = psg.get(pname) or pname
            if gname in ("", "none", "__none__"):
                continue
            res = _settings.resolve_style_group(
                gname, idx, groups, with_translation=bool(trans_cfg.get("enabled", trans_applied))
            )
            if not res:
                continue
            for sname in list(res.get("styles") or []) + (list(res.get("trans_styles") or []) if trans_applied else []):
                s = str(sname or "").strip()
                if s and s not in seen_styles:
                    seen_styles.add(s)
                    template_styles.append(s)
    except Exception:  # noqa: BLE001
        pass

    # 使用特效
    effects: list[str] = []
    eff_extras = sub_params.get("extras") if isinstance(sub_params.get("extras"), dict) else extras
    if sub_params.get("singer_color") or sub_art.get("singer_color"):
        effects.append("歌手演唱追踪")
    if sub_params.get("sweep"):
        effects.append("入场渐变")
    if sub_params.get("countdown"):
        effects.append("Intro 倒计时")
    if isinstance(eff_extras.get("singer_card"), dict) and eff_extras["singer_card"].get("enabled"):
        effects.append("演唱者卡")
    if isinstance(eff_extras.get("player"), dict) and eff_extras["player"].get("enabled"):
        effects.append("音乐播放器")

    st = storage_stats(pid)
    return {
        "id": pid,
        "dir": str(pdir),
        "title": str(meta.get("title") or "未命名"),
        "artist": str(meta.get("artist") or ""),
        "created": float(proj.get("created") or 0),
        "updated": float(proj.get("updated") or 0),
        "video_type": video_type,
        "video_url": url,
        "video_ready": video_ready,
        "video_bytes": video_bytes,
        "inst_ready": inst_ready,
        "inst_bytes": inst_bytes,
        "vocals_ready": vocals_ready,
        "vocals_bytes": vocals_bytes,
        "lyric_lines": lyric_lines,
        "ruby_count": ruby_count,
        "karaoke_lines": karaoke_lines,
        "template_ready": template_ready,
        "template_applied": template_applied,
        "template_styles": template_styles,
        "trans_ready": trans_ready,
        "trans_applied": trans_applied,
        "effects": effects,
        "export_count": len(st.get("export_paths") or []),
        "storage": st,
    }


def cleanup_cache(project_or_id: dict | str) -> dict:
    """安全删除工程中所有可重建缓存；跳过被占用文件，不抛出致命异常。"""
    import shutil

    stats = storage_stats(project_or_id)
    freed = 0
    removed = 0
    failed = 0
    for target in stats.get("cleanable_paths") or []:
        if not target.exists():
            continue
        if target.is_file():
            sz = _safe_file_size(target)
            try:
                target.unlink()
                freed += sz
                removed += 1
            except OSError:
                failed += 1
        elif target.is_dir():
            for child in sorted(target.rglob("*"), reverse=True):
                if child.is_file():
                    sz = _safe_file_size(child)
                    try:
                        child.unlink()
                        freed += sz
                        removed += 1
                    except OSError:
                        failed += 1
                elif child.is_dir():
                    try:
                        child.rmdir()
                    except OSError:
                        pass
            try:
                shutil.rmtree(target)
            except OSError:
                try:
                    target.rmdir()
                except OSError:
                    pass
    return {"freed_bytes": freed, "removed_files": removed, "failed": failed}


def cleanup_all_caches() -> dict:
    """批量清理 PROJECTS 目录下全部工程的可重建缓存。"""
    total_projects = 0
    freed = 0
    removed = 0
    failed = 0
    if not PROJECTS.is_dir():
        return {"projects": 0, "freed_bytes": 0, "removed_files": 0, "failed": 0}
    for d in PROJECTS.iterdir():
        if not d.is_dir() or not (d / "project.json").is_file():
            continue
        total_projects += 1
        res = cleanup_cache(d.name)
        freed += int(res.get("freed_bytes") or 0)
        removed += int(res.get("removed_files") or 0)
        failed += int(res.get("failed") or 0)
    return {
        "projects": total_projects,
        "freed_bytes": freed,
        "removed_files": removed,
        "failed": failed,
    }
