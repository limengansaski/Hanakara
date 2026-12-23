"""③ 自动打轴：调用 MiliKara 便携版做逐音对齐，再转成工作台的 align artifact。

MiliKara 是离线命令行工具，自带 Python / wav2vec2 模型 / ffmpeg，不监听端口：
  init → lyrics → audio → align → export alignment
这里只负责三件事：
  1. 找到 MiliKara 运行时，可手动指定并存入本地设置；
  2. 用工程的视频/音频和 ② 注音结果跑 headless 对齐，输入为 LRC 行时间与去注音正文；
  3. 把 MiliKara 的 alignment.json 转成我们自己的 units，含 base / furi / dur。

模型：NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn，CC-BY-NC-SA-4.0，仅非商用。
"""
from __future__ import annotations

import codecs
import copy
import difflib
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

from . import alignment as A
from . import assfile, audio, projects, settings, singers, storage

ENGINE_NAME = "MiliKara"
PROGRESS_RE = re.compile(r"^\[\s*([0-9.]+)%\]\s*(.*)$")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class MiliError(RuntimeError):
    """运行时缺失 / 命令失败等可读错误。"""


class Cancelled(RuntimeError):
    """用户取消。"""


# ---------------------------------------------------------------- 运行时定位
def _valid(p: Path) -> bool:
    return ((p / "python" / "python.exe").is_file()
            and (p / "python" / "Lib" / "site-packages" / "kara_align").is_dir())


def _candidates(explicit: str | Path | None = None) -> list[Path]:
    out: list[Path] = []

    def add(value) -> None:
        if value:
            out.append(Path(value).expanduser())

    add(explicit)
    add(os.environ.get("KARA_MILIKARA"))
    add(settings.load().get("milikara_dir"))
    prog = storage.program_dir()
    bases = [prog, *prog.parents]
    for base in bases[:8]:
        add(base / "milikara")
        add(base / "MiliKara")
        add(base / "MiliKara" / "MiliKara")
    add(storage.DATA / "milikara")
    return out


def detect_runtime(explicit: str | Path | None = None) -> Path | None:
    """按「手动指定 → 环境变量 → 程序目录附近 → 数据目录」找 MiliKara 根目录。"""
    for p in _candidates(explicit):
        try:
            if _valid(p):
                return p.resolve()
        except OSError:
            continue
    return None


def runtime_info(root: Path | None) -> dict:
    info = {"ok": False, "path": "", "version": "", "error": "",
            "python": "", "ffmpeg": "", "models": ""}
    if not root:
        info["error"] = "未找到 MiliKara：点「选择目录」指到解压后的 MiliKara 文件夹"
        return info
    root = Path(root)
    info["path"] = str(root)
    info["python"] = str(root / "python" / "python.exe")
    ffmpeg = root / "ffmpeg" / "bin" / "ffmpeg.exe"
    info["ffmpeg"] = str(ffmpeg) if ffmpeg.is_file() else ""
    models = root / "models"
    info["models"] = str(models) if models.is_dir() else ""
    try:
        ver = json.loads((root / "version.json").read_text(encoding="utf-8"))
        info["version"] = str(ver.get("version") or "")
    except (OSError, ValueError):
        pass
    if not (root / "python" / "python.exe").is_file():
        info["error"] = "这个文件夹里没有 python\\python.exe，不是 MiliKara 根目录"
    elif not (root / "python" / "Lib" / "site-packages" / "kara_align").is_dir():
        info["error"] = "python 里没有 kara_align，运行环境不完整"
    elif not info["models"]:
        info["error"] = "缺少 models 文件夹，模型不完整"
    else:
        info["ok"] = True
    return info


# ---------------------------------------------------------------- 输入准备
def media_path(project: dict) -> Path | None:
    return audio.project_media(project)


def _manual_starts(project: dict) -> dict[tuple[int, int], int]:
    """③→④ 手动补时轴时显式保存的 LRC 软锚点，按 (page, line) 返回。"""
    return _explicit_manual_starts(project)


def _explicit_manual_starts(project: dict) -> dict[tuple[int, int], int]:
    out: dict[tuple[int, int], int] = {}
    for key, value in (project.get("manual_anchors") or {}).items():
        try:
            page_s, line_s = str(key).split(":", 1)
            page_i, line_i = int(page_s), int(line_s)
            start = int(value)
        except (TypeError, ValueError):
            continue
        if start >= 0:
            out[(page_i, line_i)] = start
    return out


def lyric_lines(project: dict) -> list[dict]:
    """所有歌词页 → 对齐行；① 没有 LRC 时间的行可用 ④ 手工时间补锚点。"""
    manual = _manual_starts(project)
    explicit = _explicit_manual_starts(project)
    out: list[dict] = []
    for pi, page in enumerate(A._source_pages(project)):  # noqa: SLF001
        line_index = 0
        for raw in (page.get("source") or "").splitlines():
            if not raw.strip():
                continue
            start, body = A.parse_timestamp(raw)
            if not body.strip():
                continue
            plain = A.plain_text(body)
            if not plain.strip():
                continue
            if (pi, line_index) in explicit:
                start = explicit[(pi, line_index)]
            elif start is None:
                start = manual.get((pi, line_index))
            out.append({"page": pi, "name": page.get("name") or "主词",
                        "line": line_index, "raw": body, "plain": plain,
                        "start": start})
            line_index += 1
    return out


def _estimate_ms(line: dict) -> int:
    return max(900, len(line.get("plain") or "") * 180)


def _fill_starts(lines: list[dict]) -> int:
    """把缺时间戳的行按字长插值补上；返回原本就有时间戳的行数。"""
    starts = [line["start"] for line in lines]
    known = [i for i, s in enumerate(starts) if s is not None]
    if not known:
        return 0
    first, last = known[0], known[-1]
    t = int(starts[first])
    for i in range(first - 1, -1, -1):
        t = max(0, t - _estimate_ms(lines[i]))
        starts[i] = t
    t = int(starts[last])
    for i in range(last + 1, len(starts)):
        t = t + _estimate_ms(lines[i - 1])
        starts[i] = t
    for a, b in zip(known, known[1:]):
        if b - a <= 1:
            continue
        span = int(starts[b]) - int(starts[a])
        total = max(1, sum(_estimate_ms(lines[k]) for k in range(a, b)))
        acc = int(starts[a])
        for k in range(a + 1, b):
            acc += span * _estimate_ms(lines[k - 1]) / total
            starts[k] = max(int(starts[k - 1]), int(acc))
    for i, line in enumerate(lines):
        line["start"] = int(starts[i])
    return len(known)


def _is_main_page(page: int, name: str) -> bool:
    return int(page) == 0 or str(name or "") == "主词"


def _split_pages(project: dict) -> tuple[list[dict], list[dict], list[dict], list[str]]:
    """把歌词行按页切分，决定这次能对齐哪些页。

    - 有 LRC 锚点的页都参与对齐，走 lrc 模式并按时间排序喂给引擎；
    - 一个锚点都没有时，只跑主词页，走 plain 纯声学对齐；其它页本次跳过；
    - 主词页可以没有显式锚点：如果 ④ 里已经有过对齐结果 artifacts.align，
      直接把那些行时间当作软锚点用，主词无需额外补锚点即可参与 lrc 对齐；
    - 没有任何可跑页时才需要阻塞，例如只有对唱页且没有锚点。

    返回 (全部行, 页信息, 本次可跑页, 本次跳过的页名)。
    """
    lines = lyric_lines(project)
    # 主词页：没有显式锚点时，用工程里已有的④时间轴作为隐形软锚点。
    art = ((project.get("artifacts") or {}).get("align") or {})
    art_pages = {str(page.get("name") or ""): page
                 for page in (art.get("pages") or [])}
    for line in lines:
        if line.get("start") is not None:
            continue
        page_name = str(line.get("name") or "")
        if not _is_main_page(int(line["page"]), page_name):
            continue
        old_page = art_pages.get(page_name)
        if not old_page:
            continue
        page_lines = old_page.get("lines") or []
        line_index = int(line.get("line") or 0)
        if not (0 <= line_index < len(page_lines)):
            continue
        old = page_lines[line_index]
        try:
            start = int(old.get("start", 0) or 0)
            end = int(old.get("end", 0) or 0)
        except (TypeError, ValueError):
            continue
        if end > start and (start, end) != (0, 5000):
            line["start"] = start
    page_info: dict[int, dict] = {}
    for line in lines:
        pi = int(line["page"])
        item = page_info.setdefault(
            pi, {"page": pi, "name": line.get("name") or "主词",
                 "lines": 0, "anchors": 0})
        item["lines"] += 1
        if line.get("start") is not None:
            item["anchors"] += 1
    for pi, src_page in enumerate(A._source_pages(project)):  # noqa: SLF001
        page_info.setdefault(pi, {
            "page": pi, "name": src_page.get("name") or "主词",
            "lines": 0, "anchors": 0})
    pages = [page_info[i] for i in sorted(page_info)]
    non_empty = [p for p in pages if p["lines"] > 0]
    anchored = [p for p in non_empty if p["anchors"] > 0]
    if anchored:
        runnable = anchored
    else:
        runnable = [p for p in non_empty
                    if _is_main_page(p["page"], p["name"])][:1]
    runnable_ids = {int(p["page"]) for p in runnable}
    skipped = [str(p["name"]) for p in non_empty
               if int(p["page"]) not in runnable_ids]
    return lines, pages, runnable, skipped


def choose_mode(lines: list[dict]) -> str:
    """有锚点用 LRC；一个锚点都没有时只允许主词走 plain。"""
    anchors = sum(1 for line in lines if line["start"] is not None)
    return "lrc" if anchors else "plain"


def plan(project: dict) -> dict:
    lines, pages, runnable, skipped = _split_pages(project)
    media = media_path(project)
    runnable_names = [str(p["name"]) for p in runnable]
    # 本次能跑的主词可以没有锚点；被跳过的页都缺锚点，补完即可一起对齐。
    mode = ("lrc" if any(int(p["anchors"]) > 0 for p in runnable)
            else "plain")
    anchors = sum(1 for line in lines if line["start"] is not None)
    block = ""
    if not runnable:
        block = ("没有可无锚点直接对齐的主词页："
                 + ("、".join(skipped) or "对唱歌词页")
                 + " 需要 LRC 锚点，先点「手动补时轴」补几行时间")
    return {"lines": len(lines), "anchors": anchors,
            "mode": mode, "pages": pages,
            "runnable_pages": runnable_names,
            "skipped_pages": skipped,
            "missing_anchor_pages": skipped,
            "block_reason": block,
            "can_run": bool(runnable),
            "reading": bool(((project.get("artifacts") or {}).get("reading"))),
            "media": media.name if media else "",
            "media_path": str(media) if media else ""}


def _write_feed(lines: list[dict], mode: str, path: Path) -> None:
    rows: list[str] = []
    for line in lines:
        if mode == "lrc":
            ms = max(0, int(line.get("start") or 0))
            sec, frac = divmod(ms, 1000)
            minute, sec = divmod(sec, 60)
            rows.append(f"[{minute:02d}:{sec:02d}.{frac // 10:02d}]{line['plain']}")
        else:
            rows.append(line["plain"])
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def _extract_wav(media: Path, out: Path, ffmpeg: str) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    # 某些机器上 MiliKara 自带的 ffmpeg 写 E: 盘会 Permission denied，
    # 系统 ffmpeg 反而正常；优先用系统 ffmpeg，失败再退回 MiliKara 的。
    errors: list[str] = []
    seen: set[str] = set()
    for exe in (shutil.which("ffmpeg"), ffmpeg, "ffmpeg"):
        if not exe or exe in seen:
            continue
        seen.add(exe)
        cmd = [exe, "-v", "error", "-y", "-nostdin", "-i", str(media), "-vn",
               "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=1800,
                                  creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{Path(exe).name}: {exc}")
            continue
        if proc.returncode == 0 and out.is_file():
            return out
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        errors.append(f"{Path(exe).name}: {tail[-1] if tail else '未知错误'}")
        try:
            out.unlink()
        except OSError:
            pass
    raise MiliError("ffmpeg 抽取音频失败：" +
                    ("；".join(errors[-2:]) or "未知错误"))


def _env(runtime: Path, home: Path) -> dict:
    env = os.environ.copy()
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)
    ff_dir = runtime / "ffmpeg" / "bin"
    env["PATH"] = f"{ff_dir}{os.pathsep}{env.get('PATH', '')}"
    env.update({
        "KARA_ALIGN_MODELS": str(runtime / "models"),
        "KARA_ALIGN_FONTS": str(runtime / "fonts"),
        "KARA_ALIGN_FFMPEG": str(ff_dir / "ffmpeg.exe"),
        "KARA_ALIGN_HOME": str(home),
        "FONTCONFIG_FILE": str(runtime / "ffmpeg" / "etc" / "fonts" / "fonts.conf"),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    settings.apply_gpu_env(env)
    home.mkdir(parents=True, exist_ok=True)
    return env


def _pump(stream, sink: queue.Queue) -> None:
    """把子进程输出按 \\r / \\n 切行推给队列；MiliKara 的进度是 \\r 不换行。"""
    buf = ""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    try:
        while True:
            chunk = stream.read(256)
            if not chunk:
                break
            buf += decoder.decode(chunk)
            parts = re.split(r"[\r\n]", buf)
            buf = parts.pop()
            for part in parts:
                if part.strip():
                    sink.put(part)
    except (OSError, ValueError):
        pass
    finally:
        buf += decoder.decode(b"", final=True)
        if buf.strip():
            sink.put(buf)
        sink.put(None)


def _run_cli(runtime: Path, env: dict, args: list[str], log, progress,
             cancelled, pct0: int, pct1: int) -> None:
    cmd = [str(runtime / "python" / "python.exe"), "-m", "kara_align.cli", *args]
    log("› " + " ".join([args[0]] + [str(a) for a in args[1:]]))
    proc = subprocess.Popen(
        cmd, cwd=str(runtime), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
        creationflags=CREATE_NO_WINDOW)
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=_pump, args=(proc.stdout, lines), daemon=True).start()
    last = -1
    while True:
        if cancelled():
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise Cancelled()
        try:
            item = lines.get(timeout=0.15)
        except queue.Empty:
            if proc.poll() is not None and lines.empty():
                break
            continue
        if item is None:
            break
        text = item.strip()
        match = PROGRESS_RE.match(text)
        if match:
            frac = min(1.0, float(match.group(1)) / 100.0)
            pct = int(pct0 + (pct1 - pct0) * frac)
            if pct != last:
                last = pct
                progress(pct, (match.group(2).strip() or "对齐中")[:48])
            continue
        if text:
            log(text[:400])
    code = proc.wait()
    if code != 0:
        raise MiliError(f"MiliKara {args[0]} 失败，退出码 {code}")


# ---------------------------------------------------------------- 转换
def _norm_reading(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").lower()
    out = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:      # 片假名 → 平假名
            ch = chr(code - 0x60)
        if ("\u3041" <= ch <= "\u3096") or ch in ("\u30fc", "\u309b"):
            out.append(ch)
        elif "a" <= ch <= "z" or ch.isdigit():
            out.append(ch)
    return "".join(out)


def _unit_reading(unit: dict) -> str:
    if unit.get("marker"):
        return ""
    furi = unit.get("furi") or ""
    if furi:
        return _norm_reading(furi)
    base = unit.get("base") or ""
    if base == "#":
        return ""
    return _norm_reading(base)


def _plain_norm(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").lower()
    return "".join(ch for ch in text if ch.isalnum())


def _map_line(ours: list[dict], theirs: list[dict]) -> dict[int, int]:
    our_idx = [i for i, u in enumerate(ours) if _unit_reading(u)]
    our_seq = [_unit_reading(ours[i]) for i in our_idx]
    their_seq = [_norm_reading(u.get("reading", "")) for u in theirs]
    matcher = difflib.SequenceMatcher(None, our_seq, their_seq, autojunk=False)
    mapping: dict[int, int] = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                mapping[our_idx[i1 + k]] = j1 + k
        elif tag == "replace":
            for k in range(min(i2 - i1, j2 - j1)):
                mapping[our_idx[i1 + k]] = j1 + k
    return mapping


def _convert_line(our_line: dict, mk_line: dict, mk_units: list[dict]) -> dict:
    units = [dict(u) for u in our_line.get("units") or []]
    for unit in units:
        unit.pop("start", None)
        unit.pop("end", None)
        unit.pop("dur", None)
        unit["dur"] = 0
    mapping = _map_line(units, mk_units)
    n = len(units)
    starts: list[int | None] = [None] * n
    for i, mk_i in mapping.items():
        if 0 <= mk_i < len(mk_units):
            value = mk_units[mk_i].get("start_ms")
            if value is not None:
                starts[i] = int(value)
    ends = [int(u["end_ms"]) for u in mk_units if u.get("end_ms") is not None]
    line_start = min((s for s in starts if s is not None),
                     default=int(mk_line.get("start_ms") or 0))
    line_end = max(max(ends, default=0), int(mk_line.get("end_ms") or 0),
                   line_start + 10)
    i = 0
    while i < n:
        if starts[i] is not None:
            i += 1
            continue
        j = i
        while j < n and starts[j] is None:
            j += 1
        left = starts[i - 1] if i > 0 else line_start
        right = starts[j] if j < n else line_end
        count = j - i
        for k in range(count):
            if i > 0:
                starts[i + k] = int(left + round((right - left) * (k + 1) / (count + 1)))
            else:
                starts[i + k] = int(left + round((right - left) * k / max(1, count)))
        i = j
    for i in range(1, n):
        if starts[i] < starts[i - 1]:  # type: ignore[operator]
            starts[i] = starts[i - 1]  # type: ignore[assignment]
    for i in range(n):
        nxt = starts[i + 1] if i + 1 < n else line_end
        units[i]["dur"] = max(0, round((nxt - starts[i]) / 10.0))  # type: ignore[operator]
    used = sum(unit["dur"] for unit in units)
    total = max(len(units), round((line_end - line_start) / 10.0))
    if units:
        units[-1]["dur"] += max(0, total - used)
    out = {"text": our_line.get("text") or "",
           "plain": our_line.get("plain") or "",
           "start": int(line_start), "end": int(line_end), "units": units}
    if our_line.get("actor") or our_line.get("singer"):
        out["actor"] = our_line.get("actor") or our_line.get("singer")
    if our_line.get("translation_actors"):
        out["translation_actors"] = list(our_line["translation_actors"])
    return out


def _unit_starts(line: dict) -> list[int]:
    cursor = int(line.get("start", 0) or 0)
    out: list[int] = []
    for unit in line.get("units") or []:
        out.append(cursor)
        cursor += max(0, int(unit.get("dur", 0) or 0)) * 10
    return out


def convert(project: dict, align: dict,
            runnable_ids: set[int] | None = None) -> tuple[dict, dict]:
    """MiliKara alignment.json → 工作台 ③ artifact，按页 / 行 / 音组织。"""
    source = dict(project)
    # 只用 ① 歌词 / ② 注音；不带旧的时间轴兜底
    source["artifacts"] = {k: v for k, v in (project.get("artifacts") or {}).items()
                           if k != "align"}
    base = A.build(source)

    flat: list[tuple[int, int, dict]] = []
    for pi, page in enumerate(base.get("pages") or []):
        if runnable_ids is not None and pi not in runnable_ids:
            continue
        for li, line in enumerate(page.get("lines") or []):
            flat.append((pi, li, line))
    if not flat:
        raise MiliError("没有可对齐的歌词行，先完成 ① 导入歌词")

    lyrics = (align.get("lyrics") or {}).get("lines") or []
    mk_texts: dict[str, str] = {}
    for line in lyrics:
        text = line.get("text")
        if not text:
            text = "".join(seg.get("surface", "") for seg in line.get("segments") or [])
        mk_texts[line.get("id")] = text or ""
    groups: dict[str, list[dict]] = {}
    for unit in align.get("units") or []:
        groups.setdefault(unit.get("line_id"), []).append(unit)
    for value in groups.values():
        value.sort(key=lambda u: (u.get("start_ms") is None, u.get("start_ms") or 0))

    used: set[int] = set()
    plan_pairs: list[tuple[dict, int]] = []
    for index, mk_line in enumerate(align.get("lines") or []):
        text = _plain_norm(mk_texts.get(mk_line.get("line_id"), ""))
        pick = None
        if index < len(flat) and index not in used and _plain_norm(flat[index][2]["plain"]) == text:
            pick = index
        else:
            best: tuple[float, int] | None = None
            for j, (_, _, line) in enumerate(flat):
                if j in used:
                    continue
                ratio = difflib.SequenceMatcher(
                    None, _plain_norm(line["plain"]), text).ratio()
                if best is None or ratio > best[0]:
                    best = (ratio, j)
            if best and best[0] >= 0.45:
                pick = best[1]
        if pick is None:
            continue
        used.add(pick)
        plan_pairs.append((mk_line, pick))

    pages = [[dict(line) for line in page.get("lines") or []]
             for page in base.get("pages") or []]
    matched = 0
    line_meta: dict[str, tuple[int, int, dict, dict, list[dict], dict[int, int]]] = {}
    for mk_line, flat_index in plan_pairs:
        pi, li, our_line = flat[flat_index]
        mk_units = groups.get(mk_line.get("line_id"), [])
        converted = _convert_line(our_line, mk_line, mk_units)
        pages[pi][li] = converted
        mapping = _map_line(our_line.get("units") or [], mk_units)
        line_meta[str(mk_line.get("line_id"))] = (
            pi, li, our_line, converted, mk_units, mapping)
        matched += 1

    # MiliKara 的 issue 带 line_id + unit_id，如 short_unit/token_gap；
    # 转成工作台的 (page, line, unit)，供③的问题音节视图和④双击定位。
    issues: list[dict] = []
    for raw in align.get("issues") or []:
        severity = str(raw.get("severity") or "").lower()
        if severity not in ("warning", "error"):
            continue
        unit_id = raw.get("unit_id")
        if not unit_id:
            continue
        recorded = line_meta.get(str(raw.get("line_id") or ""))
        if recorded is None:
            continue
        pi, li, our_line, converted, mk_units, mapping = recorded
        mk_index = {str(unit.get("unit_id")): index
                    for index, unit in enumerate(mk_units)}
        mk_pos = mk_index.get(str(unit_id))
        if mk_pos is None:
            continue
        reverse = {mk_i: our_i for our_i, mk_i in mapping.items()}
        our_idx = reverse.get(mk_pos)
        if our_idx is None:
            mk_start = mk_units[mk_pos].get("start_ms")
            if mk_start is None:
                continue
            starts = _unit_starts(converted)
            if not starts:
                continue
            our_idx = min(range(len(starts)),
                          key=lambda i: abs(starts[i] - int(mk_start)))
        units = converted.get("units") or []
        if not (0 <= int(our_idx) < len(units)):
            continue
        unit = units[int(our_idx)]
        starts = _unit_starts(converted)
        issues.append({
            "page": pi,
            "line": li,
            "unit": int(our_idx),
            "line_no": li + 1,
            "plain": str(converted.get("plain") or ""),
            "base": str(unit.get("base") or ""),
            "furi": str(unit.get("furi") or ""),
            "start_ms": int(starts[int(our_idx)]),
            "severity": severity,
            "code": str(raw.get("code") or ""),
            "message": str(raw.get("message") or ""),
        })
    issues.sort(key=lambda item: (item["page"], item["line"], item["unit"],
                                  item["severity"], item["code"]))

    artifact = {"created": time.time(),
                "pages": [{"name": page.get("name") or "主词", "lines": lines}
                          for page, lines in zip(base.get("pages") or [], pages)]}
    singers.normalize_pages(artifact["pages"], singers.default_actor(project))
    units_total = sum(len(line.get("units") or [])
                      for page in artifact["pages"] for line in page["lines"])
    stats = align.get("stats") or {}
    coverage = align.get("coverage") or {}
    meta = {
        "engine": f"{ENGINE_NAME} {_runtime_version_text()}",
        "lines": len(flat),
        "matched": matched,
        "units": units_total,
        "coverage_full": bool(coverage.get("full")),
        "unit_coverage": round(float(stats.get("unit_coverage") or 0), 3),
        "elapsed_s": round(float(stats.get("elapsed_s") or 0), 1),
        "mode": align.get("mode") or "",
        "audio_role": align.get("audio_role") or "original",
        "issues": issues,
        "issue_count": len(issues),
        "issue_units": len({(i["page"], i["line"], i["unit"]) for i in issues}),
    }
    return artifact, meta


def _runtime_version_text() -> str:
    root = detect_runtime()
    info = runtime_info(root)
    return info.get("version") or ""


# ---------------------------------------------------------------- 主流程
def align_project(project: dict, workdir: Path, runtime: Path, progress, log,
                  cancelled, vocals: Path | None = None,
                  instrumental: Path | None = None) -> dict:
    """跑完整流程；progress(pct,msg) / log(line) / cancelled() -> bool。

    提供 vocals + instrumental 时，MiliKara 的对齐输入角色用 `vocals`：
    原曲只作为分轨校验/时长参考，不参与声学对齐。
    只提供 vocals 时按「导入人声」处理：把这条人声当作原曲输入直接对齐，
    不要求工程先剥离出伴奏。
    """
    started = time.monotonic()
    info = runtime_info(runtime)
    if not info["ok"]:
        raise MiliError(info["error"] or "MiliKara 运行时不可用")
    runtime = Path(info["path"])
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    lines = lyric_lines(project)
    if not lines:
        raise MiliError("没有歌词：先完成 ① 导入歌词 / ② 注音")
    media = media_path(project)
    if not media:
        raise MiliError("工程里没有视频或音频：新建项目时选一个本地文件")
    if vocals is None and instrumental is not None:
        raise MiliError("提供了伴奏但没有提供人声")
    stem_mode = vocals is not None and instrumental is not None
    vocal_mode = vocals is not None and instrumental is None
    if vocals is not None:
        vocals = Path(vocals)  # type: ignore[arg-type]
        if not vocals.is_file():
            raise MiliError(f"人声不存在：{vocals}")
    if stem_mode:
        instrumental = Path(instrumental)  # type: ignore[arg-type]
        if not instrumental.is_file():
            raise MiliError(f"分轨不存在：{instrumental}")

    all_lines, pages, runnable, skipped = _split_pages(project)
    if not runnable:
        raise MiliError("没有可对齐的歌词页："
                        + ("、".join(skipped) + " 需要 LRC 锚点，先点「手动补时轴」"
                           if skipped else "先完成 ① 导入歌词"))
    runnable_ids = {int(p["page"]) for p in runnable}
    lines = [line for line in all_lines if int(line["page"]) in runnable_ids]
    mode = "lrc" if any(int(p["anchors"]) > 0 for p in runnable) else "plain"
    if mode == "lrc":
        by_page: dict[int, list[dict]] = {}
        for line in lines:
            by_page.setdefault(int(line["page"]), []).append(line)
        anchors = sum(_fill_starts(pl) for pl in by_page.values())
        # 多页歌词按 LRC 时间排序后喂给引擎；convert 仍按页/行文本映射回各页。
        lines.sort(key=lambda line: (int(line.get("start") or 0),
                                     int(line["page"])))
    else:
        anchors = 0
    if skipped:
        log(f"跳过无锚点歌词页：{'、'.join(skipped)}"
            "，补 LRC 锚点后再跑可一起对齐")
    log(f"歌词 {len(lines)} 行 · {len(runnable)} 页 · "
        f"锚点 {anchors} 行 · 模式 {mode.upper()}")

    mili = workdir / "mili"
    mili.mkdir(parents=True, exist_ok=True)
    feed = mili / "lyrics.txt"
    _write_feed(lines, mode, feed)
    align_json = mili / "alignment.json"

    env = _env(runtime, mili / "home")
    proj = mili / "project"
    if proj.exists():
        shutil.rmtree(proj, ignore_errors=True)

    def _wav_matches(wav_path: Path, src_path: Path) -> bool:
        if not wav_path.is_file():
            return False
        sig_path = wav_path.with_suffix(".sig.json")
        try:
            st = src_path.stat()
            sig = json.loads(sig_path.read_text(encoding="utf-8"))
            return (isinstance(sig, dict)
                    and sig.get("path") == str(src_path.resolve())
                    and sig.get("size") == st.st_size
                    and sig.get("mtime_ns") == st.st_mtime_ns)
        except (OSError, ValueError):
            return False

    def _write_wav_sig(wav_path: Path, src_path: Path) -> None:
        try:
            st = src_path.stat()
            wav_path.with_suffix(".sig.json").write_text(json.dumps({
                "path": str(src_path.resolve()),
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
            }), encoding="utf-8")
        except OSError:
            pass

    if vocal_mode:
        log(f"对齐输入：导入人声 {vocals.name}；不依赖工程里的伴奏分轨")
        wav = mili / "audio_vocals16k.wav"
        if not _wav_matches(wav, vocals):
            progress(3, "抽取 16k 音频")
            _extract_wav(vocals, wav, info.get("ffmpeg") or "")
            _write_wav_sig(wav, vocals)
            log(f"音频已就绪：{wav.name} {wav.stat().st_size / 1048576:.1f}MB")
        audio_role = "original"
    elif stem_mode:
        log(f"对齐输入：纯人声 {vocals.name}；"
            "原曲只用于分轨校验，不参与声学对齐")
        audio_role = "vocals"
    else:
        wav = mili / "audio16k.wav"
        if not _wav_matches(wav, media):
            progress(3, "抽取 16k 音频")
            _extract_wav(media, wav, info.get("ffmpeg") or "")
            _write_wav_sig(wav, media)
            log(f"音频已就绪：{wav.name} {wav.stat().st_size / 1048576:.1f}MB")
        audio_role = "original"

    _run_cli(runtime, env, ["init", str(proj), "--mode", mode], log, progress,
             cancelled, 6, 10)
    _run_cli(runtime, env, ["lyrics", str(proj), str(feed)], log, progress,
             cancelled, 10, 18)
    if stem_mode:
        _run_cli(runtime, env, ["audio", str(proj), str(media),
                                "--role", "original"],
                 log, progress, cancelled, 18, 30)
        _run_cli(runtime, env, ["audio", str(proj), str(vocals),
                                "--role", "vocals"],
                 log, progress, cancelled, 30, 40)
        _run_cli(runtime, env, ["audio", str(proj), str(instrumental),
                                "--role", "instrumental"],
                 log, progress, cancelled, 40, 50)
        align_lo, align_hi = 50, 92
    else:
        _run_cli(runtime, env, ["audio", str(proj), str(wav),
                                "--role", "original"],
                 log, progress, cancelled, 18, 30)
        align_lo, align_hi = 30, 92
    _run_cli(runtime, env, ["align", str(proj), "--role", audio_role,
                            "--show-issues", "20"], log, progress,
             cancelled, align_lo, align_hi)
    _run_cli(runtime, env, ["export", str(proj), "alignment", "--out",
                            str(align_json)], log, progress, cancelled, 92, 95)
    if not align_json.is_file():
        raise MiliError("MiliKara 没有输出 alignment.json")
    try:
        align = json.loads(align_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MiliError(f"alignment.json 读取失败：{exc}") from exc

    # 对齐结果已落盘到 alignment.json，立即清理体积庞大的 MiliKara 临时副本
    if proj.exists():
        freed = 0
        try:
            freed = sum(f.stat().st_size for f in proj.rglob("*") if f.is_file())
        except OSError:
            pass
        shutil.rmtree(proj, ignore_errors=True)
        if freed > 0:
            log(f"已自动清理 MiliKara 临时副本，释放 {freed / 1048576:.1f} MB")

    progress(96, "转换时间轴")
    artifact, meta = convert(project, align, runnable_ids=runnable_ids)
    if skipped:
        # 本次跳过的页保留工程里原有时间轴，不清成默认 0:00–0:05
        old_pages = {str(page.get("name") or ""): page
                     for page in (((project.get("artifacts") or {}).get("align")
                                   or {}).get("pages") or [])}
        for idx, page in enumerate(artifact["pages"]):
            name = str(page.get("name") or "")
            if name in skipped:
                old = old_pages.get(name)
                if old and old.get("lines"):
                    artifact["pages"][idx] = copy.deepcopy(old)
        meta["skipped_pages"] = list(skipped)
    meta["lines"] = len(lines)
    meta["pages_included"] = [str(p["name"]) for p in runnable]
    ass_path = workdir / "timing.ass"
    try:
        assfile.save(A.to_ass(artifact), ass_path)
    except Exception as exc:  # noqa: BLE001
        log(f"ASS 写出失败，不影响编辑：{exc}")
    meta.update({
        "engine": f"{ENGINE_NAME} {info.get('version') or ''}".strip(),
        "mode": mode,
        "anchors": anchors,
        "runtime": str(runtime),
        "audio_role": audio_role,
        "audio_input": vocals.name if (stem_mode or vocal_mode) else media.name,
        "elapsed_s": round(time.monotonic() - started, 1),
        "alignment": "mili/alignment.json",
    })
    progress(100, "完成")
    return {"artifact": artifact, "meta": meta, "ass": "timing.ass"}
