"""Android (Chaquopy) ↔ Hanakara Python core JSON 桥接层。

所有公开函数均接收基础类型参数并返回 UTF-8 JSON 字符串，
便于 Kotlin / Jetpack Compose 侧统一反序列化与错误处理。
"""
from __future__ import annotations

import json
import os
import traceback
from pathlib import Path
from typing import Any


def _ok(data: Any) -> str:
    return json.dumps({"ok": True, "data": data}, ensure_ascii=False)


def _err(exc: Exception | str) -> str:
    msg = str(exc) if isinstance(exc, Exception) else exc
    return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)


def _meta(p: dict) -> dict:
    m = p.get("meta")
    return m if isinstance(m, dict) else {}


def init_android(data_dir: str, resources_dir: str = "") -> str:
    """初始化 Android 端数据目录与资源目录。"""
    try:
        os.environ["KARA_DATA"] = data_dir
        if resources_dir:
            os.environ["HANAKARA_RESOURCES"] = resources_dir

        from . import reading, storage

        p = Path(data_dir)
        p.mkdir(parents=True, exist_ok=True)
        storage.DATA = p
        storage.REASON = "Android 内部存储"

        # 如果 Chaquopy 将 resources 打包在独立路径，确保词表能定位
        if resources_dir:
            res_p = Path(resources_dir)
            if res_p.is_dir() and hasattr(reading, "_LIGHT_PATH"):
                cand = res_p / "dict_light.json.gz"
                if cand.is_file():
                    reading._LIGHT_PATH = cand  # noqa: SLF001

        rstat = reading.status()
        return _ok({
            "data_dir": str(storage.DATA),
            "reading_status": rstat,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"初始化失败: {exc}\n{traceback.format_exc(limit=3)}")


def list_projects() -> str:
    """列出所有工程摘要。"""
    try:
        from . import projects, reading

        items = []
        for p in projects.list_projects():
            meta = _meta(p)
            pages = p.get("lyrics", {}).get("pages") or []
            orig = pages[0].get("original", "") if pages else ""
            lines = [ln for ln in orig.splitlines() if ln.strip()]
            items.append({
                "id": p.get("id", ""),
                "title": meta.get("title") or p.get("title") or "未命名",
                "artist": meta.get("artist") or p.get("artist") or "",
                "album": meta.get("album") or p.get("album") or "",
                "updated": float(p.get("updated", 0) or 0),
                "line_count": len(lines),
                "ruby_count": reading.ruby_count(orig),
                "page_count": len(pages),
            })
        return _ok(items)
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def create_project(title: str, artist: str = "", album: str = "") -> str:
    """新建纯歌词/待导入媒体工程。"""
    try:
        from . import projects

        p = projects.create(
            title=(title or "").strip() or "未命名工程",
            artist=(artist or "").strip(),
            source={"type": "mobile", "path": ""},
            album=(album or "").strip(),
        )
        meta = _meta(p)
        return _ok({
            "id": p["id"],
            "title": meta.get("title") or "未命名工程",
            "artist": meta.get("artist") or "",
            "album": meta.get("album") or "",
            "pages": p["lyrics"]["pages"],
        })
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def load_project(pid: str) -> str:
    """读取单个工程的完整信息。"""
    try:
        from . import projects, reading

        p = projects.load(pid)
        meta = _meta(p)
        pages = p.get("lyrics", {}).get("pages") or [
            {"name": "主词", "original": "", "translation": "", "combined": ""}
        ]
        out_pages = []
        for pg in pages:
            orig = pg.get("original", "") or ""
            out_pages.append({
                "name": pg.get("name", "主词"),
                "original": orig,
                "translation": pg.get("translation", "") or "",
                "combined": pg.get("combined", "") or "",
                "ruby_count": reading.ruby_count(orig),
            })
        return _ok({
            "id": p.get("id", pid),
            "title": meta.get("title") or "未命名",
            "artist": meta.get("artist") or "",
            "album": meta.get("album") or "",
            "pages": out_pages,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def save_lyrics(
    pid: str,
    page_index: int,
    original: str,
    translation: str = "",
    combined: str = "",
) -> str:
    """保存指定歌词页的原文与翻译。"""
    try:
        import time
        from . import projects, reading

        p = projects.load(pid)
        pages = p.setdefault("lyrics", {}).setdefault("pages", [])
        while len(pages) <= page_index:
            pages.append({
                "name": f"页 {len(pages) + 1}",
                "original": "",
                "translation": "",
                "combined": "",
            })
        pages[page_index]["original"] = original
        pages[page_index]["translation"] = translation
        pages[page_index]["combined"] = combined
        p["lyrics"]["raw"] = pages[0].get("original", "")
        p["updated"] = time.time()
        projects.save(p)
        return _ok({
            "id": pid,
            "ruby_count": reading.ruby_count(original),
            "line_count": len([ln for ln in original.splitlines() if ln.strip()]),
        })
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def delete_project(pid: str) -> str:
    """删除指定工程。"""
    try:
        from . import projects

        projects.delete(pid)
        return _ok({"deleted": pid})
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def search_lyrics(keyword: str, source: str = "all") -> str:
    """在线多源搜索歌词（QQ / 网易云 / 酷狗 / LRCLIB）。"""
    try:
        from . import lyric_search

        results, backend = lyric_search.search_songs(
            keyword,
            source=source,
            cfg={"engine": "builtin", "limit": 12},
        )
        items = []
        for r in results:
            safe_extra = {}
            for k, v in (r.extra or {}).items():
                if isinstance(v, (str, int, float, bool)) or v is None:
                    safe_extra[k] = v
            items.append({
                "source": r.source,
                "source_label": r.source_label,
                "song_id": str(r.song_id),
                "title": r.title,
                "artist": r.artist,
                "album": r.album,
                "duration_ms": int(r.duration_ms or 0),
                "duration_text": r.duration_text,
                "extra": safe_extra,
            })
        return _ok({"backend": backend, "results": items})
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def fetch_lyrics(item_json: str) -> str:
    """拉取选中歌曲的歌词原文与翻译。"""
    try:
        from . import lyric_search

        raw = json.loads(item_json)
        item = lyric_search.SearchResult(
            source=raw["source"],
            song_id=str(raw["song_id"]),
            title=raw.get("title", ""),
            artist=raw.get("artist", ""),
            album=raw.get("album", ""),
            duration_ms=int(raw.get("duration_ms", 0) or 0),
            extra=raw.get("extra") or {},
        )
        payload = lyric_search.fetch_lyrics(item, cfg={"engine": "builtin"})
        processed = lyric_search.postprocess_lyrics(payload)
        return _ok({
            "title": item.title,
            "artist": item.artist,
            "album": item.album,
            "source_label": item.source_label,
            "original": processed.original or "",
            "translation": processed.translation or "",
            "verbatim_count": len(processed.verbatim_lines or []),
        })
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def annotate_local(text: str) -> str:
    """使用内置 JMdict 词表进行离线本地注音。"""
    try:
        from . import reading

        out = reading.annotate(text or "")
        return _ok({
            "text": out,
            "ruby_count": reading.ruby_count(out),
        })
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def annotate_online(
    text: str,
    reference: str,
    base_url: str,
    model: str,
    api_key: str,
) -> str:
    """调用 OpenAI 兼容接口进行在线 AI 注音。"""
    try:
        from . import online, reading

        res = online.annotate_online(
            text=text or "",
            reference=reference or "",
            base_url=(base_url or "").strip(),
            model=(model or "").strip(),
            api_key=(api_key or "").strip(),
        )
        out = res.get("text", "") if isinstance(res, dict) else str(res)
        return _ok({
            "text": out,
            "ruby_count": reading.ruby_count(out),
            "meta": res if isinstance(res, dict) else {},
        })
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def strip_ruby(text: str) -> str:
    """清除歌词中的 {汉字|假名} 注音标记。"""
    try:
        from . import reading

        return _ok({"text": reading.strip_ruby(text or "")})
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def convert_chinese(text: str, to_traditional: bool = False) -> str:
    """繁简转换（依赖 opencc-python-reimplemented）。"""
    try:
        from . import convert

        fn = convert.to_traditional if to_traditional else convert.to_simplified
        return _ok({"text": fn(text or "")})
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def list_singers() -> str:
    """获取全局歌手库列表。"""
    try:
        from . import singers

        return _ok(singers.load())
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


def list_styles() -> str:
    """获取全局样式列表。"""
    try:
        from . import styles

        return _ok(styles.load())
    except Exception as exc:  # noqa: BLE001
        return _err(exc)
