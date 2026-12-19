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
