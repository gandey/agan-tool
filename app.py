"""Agan's Tool 入口：本地直播素材同步工具。"""
from __future__ import annotations

import json
import threading
import time
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException, File, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.schema import ProjectState, VmixStatus, VmixInput, DynamicSource
from core.scanner import scan_folder
from core.vmix_client import (
    build_inputs, to_import_manifest, push_to_vmix, set_title_text,
    add_one_input, remove_one_source,
)
from core.status_client import fetch_live_status
from core.excel_source import (
    refresh_dynamics, read_rows, discover_title_sources, apply_row_to_vmix,
    parse_people, rows_for_fields, compose_headline, write_csv, CSV_NAME, ParseError,
)
from core.sd_generator import build_buttons
from core import sd_mcp, llm_client, sd_config, audio_mixer

BASE = Path(__file__).resolve().parent
PROJECTS = BASE / "projects"
SD_LOG = BASE / "sd_sync.log"


def _sd_log(msg: str) -> None:
    """记录 Stream Deck 同步/刷新关键事件，便于排查 MCP 异常。"""
    try:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n"
        with SD_LOG.open("a", encoding="utf-8") as f:
            f.write(line)
        if SD_LOG.stat().st_size > 200_000:
            lines = SD_LOG.read_text(encoding="utf-8").splitlines()[-300:]
            SD_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass

app = FastAPI(title="Agan's Tool", version="0.1.0")


class NoCacheStaticFiles(StaticFiles):
    """静态资源禁止缓存，避免旧版 app.js 造成菜单点击无响应。"""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp


app.mount("/static", NoCacheStaticFiles(directory=str(BASE / "static")), name="static")

_state: ProjectState | None = None
_status = VmixStatus(mode="mock")
# 动态源 Excel 的最后修改时间基线：用于"保存后自动同步"，避免每次轮询都写 Vmix
_excel_mtimes: dict[str, float] = {}


def _excel_baseline() -> None:
    """记录当前所有动态源 Excel 的 mtime 作为基线（首次加载/生成模板后调用）。"""
    if _state is None:
        return
    for d in _state.dynamics:
        p = Path(_state.root) / d.excel_relpath
        try:
            _excel_mtimes[d.key] = p.stat().st_mtime
        except Exception:
            pass


class ScanRequest(BaseModel):
    root: str


class CsvFillRequest(BaseModel):
    text: str = ""
    root: str = ""
    source: str = ""      # 目标人名条源：DynamicSource.key 或 vMix 输入编号


class BrowseRequest(BaseModel):
    path: str = ""


class AddInputRequest(BaseModel):
    local_id: str


class RemoveInputRequest(BaseModel):
    key: str = ""
    local_id: str = ""


class VmixRenameRequest(BaseModel):
    key: str = ""
    title: str = ""


class MaterialRenameRequest(BaseModel):
    local_id: str = ""
    name: str = ""


class SdSelectionRequest(BaseModel):
    keys: list[str] = []
    audio_keys: list[str] = []


class AudioSelectRequest(BaseModel):
    keys: list[str] = []


class FindRequest(BaseModel):
    name: str


class LlmConfigRequest(BaseModel):
    provider: str = ""
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    temperature: float | None = None
    timeout: float | None = None
    clear_key: bool = False


class SdConfigRequest(BaseModel):
    default_action: str = "cut"
    per_source: dict = {}


class AudioControlRequest(BaseModel):
    action: str
    input: str = ""
    bus: str = ""
    on: bool = False
    value: int | None = None
    op: str = ""


def _shortcuts() -> list[dict]:
    """常用目录快捷入口。"""
    home = Path.home()
    items = [
        ("桌面", home / "Desktop"),
        ("下载", home / "Downloads"),
        ("文档", home / "Documents"),
        ("工作区", home / "WorkBuddy"),
    ]
    return [{"name": n, "path": str(p)} for n, p in items if p.exists()]


@app.get("/api/browse/roots")
async def browse_roots():
    """返回磁盘盘符 + 快捷目录。"""
    import string
    drives = []
    for letter in string.ascii_uppercase:
        d = Path(f"{letter}:\\")
        if d.exists():
            drives.append({"name": f"{letter}:\\", "path": str(d)})
    return {"drives": drives, "shortcuts": _shortcuts()}


@app.post("/api/browse")
async def browse(req: BrowseRequest):
    """列出指定目录下的子目录。"""
    path = Path(req.path) if req.path else None
    if path is not None and (not path.exists() or not path.is_dir()):
        raise HTTPException(status_code=400, detail="目录不存在")
    children = []
    if path is not None:
        try:
            for child in sorted(path.iterdir(), key=lambda p: p.name):
                if child.is_dir():
                    children.append({"name": child.name, "path": str(child)})
        except PermissionError:
            raise HTTPException(status_code=403, detail="无权限访问该目录")
    return {"current": str(path) if path else "", "children": children, "shortcuts": _shortcuts() if path is None else []}


@app.post("/api/browse/find")
async def browse_find(req: FindRequest):
    """按文件夹名在本机常见位置定位完整路径（供浏览器拖入文件夹时使用）。

    浏览器出于安全不提供绝对路径，只给出文件夹名；这里由后端在
    桌面/下载/文档/工作区以及各盘符浅层目录中查找同名文件夹。
    """
    import string
    from collections import deque

    name = (req.name or "").strip()
    if not name:
        return {"matches": []}

    roots = [s["path"] for s in _shortcuts()]
    roots += [str(Path(f"{c}:\\")) for c in string.ascii_uppercase if Path(f"{c}:\\").exists()]

    matches: list[str] = []
    seen: set[str] = set()
    skip = {"windows", "program files", "program files (x86)", "programdata",
            "$recycle.bin", "system volume information", "appdata", "node_modules",
            ".git", "__pycache__"}

    def walk(base: str, max_depth: int):
        q = deque([(Path(base), 0)])
        while q and len(matches) < 20:
            cur, depth = q.popleft()
            try:
                for child in cur.iterdir():
                    if not child.is_dir():
                        continue
                    low = child.name.lower()
                    if low == name.lower():
                        p = str(child)
                        if p not in seen:
                            seen.add(p)
                            matches.append(p)
                    elif depth + 1 < max_depth and low not in skip and not low.startswith("$"):
                        q.append((child, depth + 1))
            except (PermissionError, OSError):
                continue

    for r in roots:
        walk(r, 3)
        if len(matches) >= 20:
            break
    return {"matches": matches}


@app.get("/", response_class=HTMLResponse)
async def index():
    ver = max((BASE / "static" / "style.css").stat().st_mtime_ns,
              (BASE / "static" / "app.js").stat().st_mtime_ns)
    return (BASE / "templates" / "index.html").read_text(encoding="utf-8").replace("__ASSET_VER__", str(ver))


@app.get("/api/health")
async def health():
    return {"ok": True, "service": "Agan's Tool", "version": "0.1.0"}


def _reconcile_synced() -> None:
    """把「本地素材已同步」状态与 vMix 中实际存在的源对齐。

    服务重启或页面刷新导致内存映射丢失时，只要 vMix 里的源还在，
    就能自动恢复每条素材的同步状态，无需重新同步一遍。
    """
    if _state is None:
        return
    from core.status_client import get_inputs
    current = get_inputs()
    for i in _state.inputs:
        lid = i.local_id
        if lid in _state.synced:
            continue
        match = None
        if i.type == "VideoList":
            # VideoList 的标题形如「<显示名> - <当前播放项>」，会随播放项变化；
            # 只按「该组 m3u 里某个视频的文件名出现在标题里」匹配，找不到就不硬配，
            # 避免把别的项目的 List 源误认成本项目的循环组（曾导致改名改错源）。
            stems: list[str] = []
            try:
                for line in Path(i.source).read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        stems.append(Path(line).stem)
            except Exception:
                pass
            match = next((s for s in current
                          if s["type"] == "VideoList" and any(st and st in s.get("title", "") for st in stems)), None)
        else:
            match = next((s for s in current
                          if s["type"] == i.type
                          and Path(s["title"]).stem == i.title), None)
        if match:
            _state.synced[lid] = {
                "key": match["key"], "number": match["number"],
                "title": match["title"], "type": match["type"],
                "local_title": i.title,
            }


@app.get("/api/state")
async def get_state():
    if _state is None:
        return {"active": False}
    _reconcile_synced()
    return {"active": True, "state": _state.to_dict()}


@app.post("/api/state/reset")
async def reset_state():
    global _state
    _state = None
    return {"ok": True}


@app.post("/api/scan")
async def scan(req: ScanRequest):
    global _state
    try:
        result = scan_folder(req.root)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    name = Path(req.root).name
    _state = ProjectState(name=name, root=req.root, scan=result, status=_status)
    # 扫描后自动生成输入定义（仅生成清单，不写入 vMix），素材项可立即逐条同步
    inputs, dynamics = build_inputs(result)
    _state.inputs = inputs
    # 先按 vMix 中真实标题源（人名条等）发现数据源并生成对应 Excel
    from core.status_client import get_inputs, get_title_fields
    discovered = discover_title_sources(
        Path(req.root), get_inputs, get_title_fields, [],
    )
    # 去掉与已发现标题源 Excel 同名的旧动态源，避免重复
    named = {d.excel_relpath for d in discovered}
    extra = [d for d in dynamics if d.excel_relpath not in named]
    _state.dynamics = refresh_dynamics(Path(req.root), discovered + extra)
    _excel_baseline()
    _reconcile_synced()
    saved_keys = sd_config.load().get("selected_keys") or []
    valid_keys = {x["key"] for x in get_inputs() if x.get("key")}
    _state.sd_selected_keys = [k for k in saved_keys if k in valid_keys]
    return {
        "scan": result.to_dict(),
        "status": _status.to_dict(),
        "inputs": [i.to_dict() for i in inputs],
        "dynamics": [d.to_dict() for d in _state.dynamics],
        "synced": _state.synced,
    }


@app.post("/api/sync")
async def sync():
    global _state
    if _state is None or _state.scan is None:
        raise HTTPException(status_code=400, detail="请先扫描文件夹")
    inputs, dynamics = build_inputs(_state.scan)
    _state.inputs = inputs
    _state.dynamics = refresh_dynamics(Path(_state.root), dynamics)
    summary = "、".join(f"{i.number}:{i.title}({i.type})" for i in inputs)
    return {
        "inputs": [i.to_dict() for i in inputs],
        "dynamics": [d.to_dict() for d in dynamics],
        "summary": summary,
        "status": _status.to_dict(),
    }


def _csv_sources() -> list[dict]:
    """当前项目里每个标题源（人名条）及其对应 CSV 文件名。"""
    if _state is None:
        return []
    out = []
    for d in _state.dynamics:
        # 只列出真正绑定到 vMix 标题源的数据源；项目里普通 Excel 生成的占位动态源不参与人名条 CSV
        if not d.vmix_input_number or not d.vmix_key:
            continue
        csv_name = Path(d.excel_relpath).stem + ".csv"
        out.append({
            "key": d.key,
            "number": d.vmix_input_number,
            "title": d.title,
            "csv": csv_name,
            "excel": d.excel_relpath,
            "fields": d.fields,
            "exists": (Path(_state.root) / csv_name).is_file(),
        })
    return out


@app.get("/api/csv/sources")
async def csv_sources():
    """列出可写入的目标人名条源，供网页选择「具体哪一个」。"""
    return {"sources": _csv_sources(), "root": _state.root if _state else ""}


@app.post("/api/csv/fill")
async def csv_fill(req: CsvFillRequest):
    """把粘贴的文本用 AI 理解成人物记录，按目标人名条源的字段写入对应 CSV。

    - 大模型从凌乱文本中提取 姓名/性别/职称/单位；不可用时退回本地规则解析。
    - 人名条只有「主文本 + 副文本」两列时：主文本 = 姓名 + 职称（2 字姓名用全角空格补到 3 字宽，
      与 3 字姓名对齐），副文本 = 单位；若目标源字段本身就是独立的 姓名/性别/职称/单位，则逐列填入。
    - 只写 CSV，不改动 Vmix、不自动导入；有多个标题源时必须显式指定 source。
    """
    from fastapi.concurrency import run_in_threadpool

    root = (req.root or "").strip() or (_state.root if _state else "")
    if not root:
        raise HTTPException(status_code=400, detail="请先扫描项目文件夹，或粘贴项目路径")
    folder = Path(root)
    if not folder.is_dir():
        raise HTTPException(status_code=400, detail=f"项目文件夹不存在：{root}")
    if not (req.text or "").strip():
        raise HTTPException(status_code=400, detail="请先粘贴人名文本")

    sources = _csv_sources()
    chosen = None
    key = (req.source or "").strip()
    if key:
        chosen = next((s for s in sources
                       if s["key"] == key or str(s["number"]) == key), None)
        if not chosen:
            raise HTTPException(status_code=400, detail=f"未找到目标人名条源：{key}")
    elif len(sources) == 1:
        chosen = sources[0]
    elif len(sources) > 1:
        raise HTTPException(status_code=400,
                            detail="当前有多个人名条源，请先选择要写入具体哪一个")

    def run() -> dict:
        fields = list(chosen.get("fields") or []) if chosen else []
        if chosen and not fields:
            from core.status_client import get_title_fields
            fields = get_title_fields(str(chosen["number"]))
        try:
            people, ai_used, note = parse_people(req.text)
        except ParseError as e:
            raise HTTPException(status_code=400, detail=str(e))
        rows = rows_for_fields(fields, people)
        if not rows:
            raise HTTPException(status_code=400, detail="没有可写入的人名行")
        csv_name = chosen["csv"] if chosen else CSV_NAME
        target = folder / csv_name
        write_csv(target, rows)
        preview = []
        for p, cells in list(zip(people, rows))[:8]:
            preview.append({
                "name": p.get("name", ""), "gender": p.get("gender", ""),
                "role": p.get("role", ""), "org": p.get("org", ""),
                "headline": compose_headline(p.get("name", ""), p.get("role", "")),
                "cells": cells,
            })
        return {
            "ok": True,
            "path": str(target),
            "csv": csv_name,
            "count": len(rows),
            "source": chosen,
            "fields": fields,
            "ai": ai_used,
            "note": note,
            "preview": preview,
        }

    return await run_in_threadpool(run)


@app.post("/api/dynamic/discover")
async def dynamic_discover():
    """从 vMix 当前标题源（人名条/GT/Xaml）发现数据源并生成对应 Excel 模板。

    用户「在 vMix 新建人名条源 → 点刷新源」时调用：会为每个标题源在项目
    根目录生成以源名命名的 Excel（列头 = 该源可写文本字段），随后读回内容。
    重复调用不会覆盖用户已填写的 Excel，也不会产生重复文件。
    """
    global _state
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描项目文件夹")
    from core.status_client import get_inputs, get_title_fields
    before_keys = {d.vmix_key for d in _state.dynamics if d.vmix_key}
    discovered = discover_title_sources(
        Path(_state.root), get_inputs, get_title_fields, _state.dynamics,
    )
    # 本次新发现（之前没绑定过）的标题源数量：仅标题源改名等场景不算新增，前端据此决定是否提示
    added = sum(1 for d in discovered if d.vmix_key and d.vmix_key not in before_keys)
    # 保留非标题源类型的旧动态源（例如从文件夹里 Excel 生成的），按文件名去重
    named = {d.excel_relpath for d in discovered}
    keep = [d for d in _state.dynamics
            if not d.vmix_key and d.excel_relpath not in named]
    _state.dynamics = refresh_dynamics(Path(_state.root), discovered + keep)
    _excel_baseline()
    created = [d.excel_relpath for d in discovered
               if (Path(_state.root) / d.excel_relpath).exists()]
    return {
        "ok": True,
        "dynamics": [d.to_dict() for d in _state.dynamics],
        "created": created,
        "count": len(discovered),
        "added": added,
    }


@app.get("/api/dynamic/watch")
async def dynamic_watch():
    """检测 Excel 是否被修改保存；变化则重新读取并自动同步选中行到 Vmix 源。

    前端低频轮询此接口即可实现「填写并保存 → 自动同步」，无需手动点同步。
    """
    global _state
    if _state is None or not _state.dynamics:
        return {"changed": False, "dynamics": []}
    changed: list[dict] = []
    for d in _state.dynamics:
        p = Path(_state.root) / d.excel_relpath
        try:
            mtime = p.stat().st_mtime
        except Exception:
            continue
        if d.key in _excel_mtimes and mtime <= _excel_mtimes[d.key] + 1e-6:
            continue
        _excel_mtimes[d.key] = mtime
        d.rows = read_rows(p)
        if d.selected_index >= len(d.rows):
            d.selected_index = 0
        applied = None
        if d.vmix_input_number and d.rows:
            applied = apply_row_to_vmix(d, d.rows[d.selected_index])
        changed.append({"key": d.key, "rows": len(d.rows), "apply": applied})
    if not changed:
        return {"changed": False, "dynamics": []}
    return {"changed": True,
            "dynamics": [d.to_dict() for d in _state.dynamics],
            "changed_keys": [c["key"] for c in changed],
            "applied": [c["apply"] for c in changed if c["apply"]]}


@app.post("/api/dynamic/{key}/refresh")
async def dynamic_refresh(key: str, apply: bool = True):
    """用户在 Excel 里改完保存后，重新读取内容；默认把当前选中行同步到 Vmix 源。"""
    global _state
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    for d in _state.dynamics:
        if d.key == key:
            d.rows = read_rows(Path(_state.root) / d.excel_relpath)
            result = {"dynamic": d.to_dict()}
            if apply and d.vmix_input_number and d.rows:
                if d.selected_index >= len(d.rows):
                    d.selected_index = 0
                result["apply"] = apply_row_to_vmix(d, d.rows[d.selected_index])
                result["current"] = d.rows[d.selected_index]
            return result
    raise HTTPException(status_code=404, detail="未找到动态数据源")


@app.post("/api/dynamic/{key}/select")
async def dynamic_select(key: str, index: int = 0):
    """点选某条数据（人名条切换），并把该行自动写回 Vmix 标题源。"""
    global _state
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    for d in _state.dynamics:
        if d.key == key:
            if index < 0 or index >= len(d.rows):
                raise HTTPException(status_code=400, detail="索引超出范围")
            d.selected_index = index
            result = {"dynamic": d.to_dict(), "current": d.rows[index]}
            if d.vmix_input_number:
                result["apply"] = apply_row_to_vmix(d, d.rows[index])
            return result
    raise HTTPException(status_code=404, detail="未找到动态数据源")


@app.get("/api/sync/manifest")
async def sync_manifest():
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    return to_import_manifest(_state.inputs)


def _build_sd_from_selection() -> dict:
    """根据用户在 vMix 源列表中勾选的 key，生成 Stream Deck 按钮配置。"""
    if _state is None:
        return {"version": 1, "profile": "escaleta-selected", "button_count": 0, "buttons": []}
    from core.status_client import get_inputs
    current = {x["key"]: x for x in get_inputs() if x.get("key")}
    buttons = []
    for key in _state.sd_selected_keys:
        src = current.get(key)
        if not src:
            continue  # 已被删除的源不再生成按钮
        buttons.append({
            "index": len(buttons),
            "label": src["title"],
            "type": "vmix-source",
            "action": {"function": "Cut", "input": src["number"]},
            "hint": src["type"],
            "vmix_key": key,
        })
    return {
        "version": 1,
        "profile": "escaleta-selected",
        "button_count": len(buttons),
        "buttons": buttons,
    }


@app.get("/api/streamdeck/buttons")
async def streamdeck_buttons():
    return _build_sd_from_selection()


@app.post("/api/streamdeck/buttons")
async def streamdeck_buttons_select(req: SdSelectionRequest):
    """设置勾选的 vMix 源，返回对应的按钮配置。"""
    global _state
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    _state.sd_selected_keys = req.keys
    return _build_sd_from_selection()


@app.get("/api/streamdeck/target")
async def streamdeck_target():
    """探测真实 Stream Deck 的同步目标（profile/页面/当前按钮）。"""
    try:
        return sd_mcp.probe()
    except Exception as e:
        return {"connected": False, "error": str(e)[:200]}


# ---------- 大模型设置 ----------
@app.get("/api/llm/config")
async def llm_config_get():
    return llm_client.public_config()


@app.post("/api/llm/config")
async def llm_config_save(req: LlmConfigRequest):
    return llm_client.save_config(req.model_dump())


@app.post("/api/llm/test")
async def llm_test():
    return llm_client.test_connection()


@app.post("/api/llm/asr")
async def llm_asr(file: UploadFile = File(...)):
    """语音识别：接收 multipart/form-data 的录音，调语音识别接口转文字（人名条粘贴框语音输入用）。"""
    from fastapi.concurrency import run_in_threadpool
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="音频为空")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="音频超过 8 MiB，请缩短后重试")
    try:
        return await run_in_threadpool(
            lambda: llm_client.asr_transcribe(data, file.filename or "audio.wav")
        )
    except llm_client.LlmError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------- 音频面板：vMix 里的音频源 ----------
@app.get("/api/audio")
async def audio_get():
    """实时音频快照：总线 M/A/B 状态 + 全部带音频的输入。"""
    return audio_mixer.state()


@app.post("/api/audio/control")
async def audio_post(req: AudioControlRequest):
    """音频控制：总线接入/撤出、音量、静音；返回最新快照。"""
    from fastapi.concurrency import run_in_threadpool
    try:
        return await run_in_threadpool(audio_mixer.control, req.model_dump())
    except audio_mixer.AudioError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/audio/toggle")
async def audio_toggle(key: str = "", kind: str = "", bus: str = "", input: str = ""):
    """Stream Deck 子菜单开关（网站动作后台 GET）：把某路音频的 M/A/B 接入或静音状态取反。"""
    from fastapi.concurrency import run_in_threadpool
    try:
        res = await run_in_threadpool(audio_mixer.toggle, key or input, kind, bus)
    except audio_mixer.AudioError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # 开关按完立即刷新对应图标灯态（后台进行，不阻塞 Stream Deck 的 GET）
    threading.Thread(target=_refresh_icons_soon, daemon=True, name="audio-toggle-refresh").start()
    src = res.get("source") or {}
    return {
        "ok": True, "on": res.get("on"), "title": res.get("title", ""),
        "buses": src.get("buses", []), "muted": src.get("muted", False),
    }


@app.post("/api/streamdeck/audio-select")
async def streamdeck_audio_select(req: AudioSelectRequest):
    """保存音频面板勾选的、要同步成 Stream Deck 子菜单按钮的音频源 key。"""
    return {"audio_selected": sd_config.set_audio_selected(req.keys)}


# ---------- Stream Deck 按钮动作配置 ----------
@app.get("/api/streamdeck/config")
async def sd_config_get():
    return sd_config.load()


@app.post("/api/streamdeck/config")
async def sd_config_save(req: SdConfigRequest):
    return sd_config.save(req.model_dump())


def _sd_sync_sources(cfg: dict, keys: list[str], audio_keys: list[str]) -> tuple[list[dict], list[str]]:
    """组装本次同步按钮清单：画面源（切输出/预切）+ 音频源（子菜单：M/A/B 与静音开关）。"""
    from core.status_client import get_inputs
    current = {x["key"]: x for x in get_inputs() if x.get("key")}
    sources: list[dict] = []
    seen_keys: set[str] = set()
    for key in keys:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        src = current.get(key)
        if not src:
            continue
        sources.append({
            "number": src.get("number", ""),
            "title": src.get("title", ""),
            "key": key,
            "type": src.get("type", ""),
            "sd_action": sd_config.action_for(key, cfg),
        })
    snap = audio_mixer.state()
    audio_by_key = {str(s.get("key") or ""): s for s in snap.get("sources", []) if s.get("key")}
    picked_audio: list[str] = []
    for k in audio_keys:
        k = str(k or "")
        a = audio_by_key.get(k)
        if not a or k in picked_audio:
            continue
        picked_audio.append(k)
        sources.append({
            "kind": "audio",
            "number": a.get("number", ""),
            "title": a.get("title", ""),
            "key": k,
            "type": a.get("type", ""),
            "sd_action": {"type": "audio"},
        })
    return sources, picked_audio


@app.post("/api/streamdeck/sync")
async def streamdeck_sync(req: SdSelectionRequest):
    """按配置的动作（切输出 / 预切）同步画面源按钮，并给勾选的音频各写一个子菜单文件夹按钮。"""
    cfg = sd_config.load()
    sources, picked_audio = _sd_sync_sources(cfg, req.keys, req.audio_keys)
    if not sources:
        raise HTTPException(status_code=400, detail="请先勾选要同步的源或音频")
    from fastapi.concurrency import run_in_threadpool
    _sd_log(f"sync start: {len(sources)} buttons ({len(picked_audio)} audio) -> "
            f"{[(s.get('kind', 'source'), s['number'], s.get('sd_action')) for s in sources]}")
    try:
        result = await run_in_threadpool(lambda: sd_mcp.sync_buttons(sources, replace=True))
        if _state is not None:
            _state.sd_selected_keys = req.keys
        sd_config.set_selected_keys(req.keys)
        sd_config.set_audio_selected(picked_audio)
        _sd_log(f"sync ok: deleted={result.get('deleted')} success={result.get('success')}/{result.get('total')} "
                f"icons={[w.get('icon') for w in result.get('written', [])]}")
        return result
    except Exception as e:
        tb = traceback.format_exc()
        _sd_log(f"sync FAIL: {type(e).__name__}: {e}\n{tb}")
        raise HTTPException(status_code=400, detail=f"同步失败：{type(e).__name__}: {e}")
    except BaseException as e:
        # 记录 CancelledError 等非 Exception 异常，避免 500 无任何线索
        _sd_log(f"sync BASE FAIL: {type(e).__name__}: {e}\n{traceback.format_exc()}")
        raise


@app.get("/api/streamdeck/download")
async def streamdeck_download():
    from fastapi.responses import Response
    data = json.dumps(_build_sd_from_selection(), ensure_ascii=False, indent=2)
    return Response(
        content=data.encode("utf-8"),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="streamdeck-buttons.json"'},
    )


@app.get("/api/vmix/info")
async def vmix_info():
    """探测真实 vMix 版本与当前输入源。"""
    from core.status_client import get_version, get_inputs
    version = get_version()
    return {
        "connected": version is not None,
        "version": version,
        "inputs": get_inputs(),
        "synced": _state.synced if _state else {},
        "sd_selected_keys": _state.sd_selected_keys if _state else [],
    }


@app.post("/api/vmix/add")
async def vmix_add(req: AddInputRequest):
    """单条同步一个本地素材到 vMix。"""
    global _state
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    target = next((i for i in _state.inputs if i.local_id == req.local_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="未找到该素材，请先同步生成清单")
    res = add_one_input(target)
    if res["ok"] and res["key"]:
        _state.synced[req.local_id] = {
            "key": res["key"],
            "number": res["number"],
            "title": res["actual_title"],
            "type": res["type"],
            "local_title": target.title,
        }
    from core.status_client import get_inputs
    return {**res, "synced": _state.synced, "inputs": get_inputs()}


@app.post("/api/vmix/remove")
async def vmix_remove(req: RemoveInputRequest):
    """删除 vMix 中的单个源：vMix 区传 key，本地素材区传 local_id。"""
    global _state
    key = req.key
    if not key and req.local_id and _state is not None:
        info = _state.synced.get(req.local_id)
        key = (info or {}).get("key", "")
    if not key:
        raise HTTPException(status_code=400, detail="未找到要删除的 vMix 源（该素材可能尚未同步）")
    res = remove_one_source(key)
    if _state is not None:
        for lid, info in list(_state.synced.items()):
            if info.get("key") == key:
                del _state.synced[lid]
        _state.sd_selected_keys = [k for k in _state.sd_selected_keys if k != key]
    from core.status_client import get_inputs
    return {**res, "synced": _state.synced if _state else {}, "inputs": get_inputs()}


_BAD_NAME_CHARS = set('\\/:*?"<>|')


def _clean_new_name(raw: str, what: str = "名称") -> str:
    """校验改名输入：非空、不超过 80 字、不含路径/非法字符、不以点或空格结尾。"""
    s = (raw or "").strip()
    if not s:
        raise HTTPException(status_code=400, detail=f"{what}不能为空")
    if len(s) > 80:
        raise HTTPException(status_code=400, detail=f"{what}太长（最多 80 个字符）")
    if any(c in _BAD_NAME_CHARS for c in s) or any(ord(c) < 32 for c in s):
        raise HTTPException(status_code=400, detail='名称不能包含 \\ / : * ? " < > | 等字符')
    s = s.rstrip(" .")
    if not s:
        raise HTTPException(status_code=400, detail=f"{what}不能只由点或空格组成")
    return s


def _wait_title_changed(key: str, expect: str, prefix_match: bool = False,
                        tries: int = 12, interval: float = 0.25):
    """SetInputName 后轮询 vMix 状态 XML，等标题真正生效（vMix 状态刷新是异步的）。

    VideoList 源的标题是「<显示名> - <当前播放项>」，设完显示名后还会带播放项后缀，
    这种情况用 prefix_match=True 视为生效。
    """
    from core.status_client import get_inputs
    actual, src = "", None
    for _ in range(tries):
        time.sleep(interval)
        hit = next((x for x in get_inputs() if x.get("key") == key), None)
        if hit is not None:
            src = hit
            actual = hit.get("title", "") or ""
            if _title_matches(actual, expect, prefix_match):
                break
    return actual, src


def _title_matches(actual: str, expect: str, prefix_match: bool = False) -> bool:
    return actual == expect or (prefix_match and actual.startswith(expect + " - "))


@app.post("/api/vmix/rename")
async def vmix_rename(req: VmixRenameRequest):
    """修改 Vmix 里某个源的显示名称（SetInputName）。

    vMix 26 的怪癖：新名称与源的原始名称完全相同时会被静默忽略（返回成功但标题不变），
    所以改完必须回读状态确认，未生效就当失败返回，避免界面显示成功实际没改。
    """
    from fastapi.concurrency import run_in_threadpool
    from core.status_client import get_inputs, send_command

    def run() -> dict:
        title = _clean_new_name(req.title, "源名称")
        key = (req.key or "").strip()
        if not key:
            raise HTTPException(status_code=400, detail="缺少要改名的源标识")
        cur = next((x for x in get_inputs() if x.get("key") == key), None)
        if cur is None:
            raise HTTPException(status_code=404, detail="Vmix 中未找到这个源（可能已被删除），请刷新源列表")
        old = cur.get("title", "")
        if title == old:
            raise HTTPException(status_code=400, detail="名称没有变化")
        ok, resp = send_command("SetInputName", {"Input": key, "Value": title})
        if not ok:
            raise HTTPException(status_code=400, detail=f"Vmix 改名失败：{resp}")
        is_list = cur.get("type") == "VideoList"
        actual, _src = _wait_title_changed(key, title, is_list)
        if not _title_matches(actual, title, is_list):
            raise HTTPException(
                status_code=400,
                detail="Vmix 没有采纳这个名称（vMix 26 会忽略与源原始文件名完全相同的名称），请换一个名称",
            )
        if _state is not None:
            for info in _state.synced.values():
                if info.get("key") == key:
                    info["title"] = actual
            for d in _state.dynamics:
                if d.vmix_key == key:
                    d.title = actual
        return {"ok": True, "key": key, "number": cur.get("number", ""),
                "title": actual, "old_title": old}

    return await run_in_threadpool(run)


@app.post("/api/material/rename")
async def material_rename(req: MaterialRenameRequest):
    """本地素材改名：真实重命名磁盘文件 / 循环组文件夹；已同步到 Vmix 的源标题一起改。"""
    from fastapi.concurrency import run_in_threadpool
    from core.status_client import send_command

    def run() -> dict:
        if _state is None or _state.scan is None:
            raise HTTPException(status_code=400, detail="请先扫描项目文件夹")
        root = Path(_state.root)
        lid = (req.local_id or "").strip()
        name = _clean_new_name(req.name, "素材名称")
        old_lid = lid
        vmix_target = ""
        if lid.startswith("file:"):
            rel = lid[len("file:"):]
            item = next((i for i in _state.scan.root_items if i.relpath == rel), None)
            if item is None:
                raise HTTPException(status_code=404, detail="未找到该素材，请重新扫描项目文件夹")
            if item.kind == "excel":
                raise HTTPException(status_code=400, detail="表格/数据文件不支持在这里改名")
            src_path = root / Path(rel)
            if not src_path.is_file():
                raise HTTPException(status_code=404, detail=f"磁盘上找不到文件：{rel}")
            if name == src_path.stem:
                raise HTTPException(status_code=400, detail="名称没有变化")
            new_path = src_path.with_name(name + src_path.suffix)
            if new_path.exists():
                raise HTTPException(status_code=400, detail=f"已存在同名文件：{new_path.name}")
            try:
                src_path.rename(new_path)
            except OSError as e:
                raise HTTPException(status_code=400,
                                    detail=f"改名失败：{e.strerror or e}（文件可能正被 Vmix 或其他程序占用）")
            new_lid = "file:" + (Path(rel).parent / new_path.name).as_posix()
            vmix_target = new_path.name  # 与 Vmix 文件型源的标题风格一致（含扩展名）
        elif lid.startswith("group:"):
            gname = lid[len("group:"):]
            group = next((g for g in _state.scan.loop_groups if g.name == gname), None)
            if group is None:
                raise HTTPException(status_code=404, detail="未找到该循环组，请重新扫描项目文件夹")
            if name == gname:
                raise HTTPException(status_code=400, detail="名称没有变化")
            src_dir, dst_dir = root / gname, root / name
            if dst_dir.exists():
                raise HTTPException(status_code=400, detail=f"已存在同名文件夹：{name}")
            try:
                src_dir.rename(dst_dir)
            except OSError as e:
                raise HTTPException(status_code=400,
                                    detail=f"改名失败：{e.strerror or e}（文件夹可能正被 Vmix 或其他程序占用）")
            new_lid = "group:" + name
            vmix_target = name
            # 旧的循环播放列表（.playlists/<项目名>/<旧组名>.m3u）作废，重建时会生成新的
            try:
                (BASE / ".playlists" / root.name / f"{gname}.m3u").unlink(missing_ok=True)
            except OSError:
                pass
        else:
            raise HTTPException(status_code=400, detail="不支持的素材标识")

        # 重新扫描并重建输入清单（local_id 随新名称变化）
        scan = scan_folder(str(root))
        inputs, _unused = build_inputs(scan)
        _state.scan = scan
        _state.inputs = inputs

        # 同步映射迁移：旧 local_id -> 新 local_id；已同步的把绑定的 Vmix 源标题一并改掉
        synced = _state.synced.pop(old_lid, None)
        vmix_res = None
        if synced and synced.get("key"):
            key = synced["key"]
            is_list = synced.get("type") == "VideoList"
            ok, _resp = send_command("SetInputName", {"Input": key, "Value": vmix_target})
            actual, src = _wait_title_changed(key, vmix_target, is_list)
            info = dict(synced)
            if src is not None:
                info["number"] = src.get("number", info.get("number", ""))
                info["type"] = src.get("type", info.get("type", ""))
                if actual:
                    info["title"] = actual
            info["local_title"] = name
            _state.synced[new_lid] = info
            vmix_res = {
                "attempted": True,
                "ok": bool(ok) and _title_matches(actual, vmix_target, is_list),
                "title": info.get("title", ""),
                "target": vmix_target,
                "key": key,
            }
        return {
            "ok": True,
            "old_local_id": old_lid,
            "local_id": new_lid,
            "name": name,
            "vmix": vmix_res,
            "scan": scan.to_dict(),
            "inputs": [i.to_dict() for i in inputs],
            "synced": _state.synced,
        }

    return await run_in_threadpool(run)


@app.post("/api/sync/push")
async def sync_push(clear_existing: bool = False):
    """把当前输入清单真正推送到 vMix。"""
    global _status
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    result = push_to_vmix(_state.inputs, clear_existing=clear_existing)
    live = fetch_live_status()
    if live is not None:
        _status = live
    return {**result, "status": _status.to_dict()}


@app.post("/api/dynamic/{key}/apply")
async def dynamic_apply(key: str, row: int = 0, field: str = "Headline"):
    """把人名条某条数据写入 vMix title 源。"""
    if _state is None:
        raise HTTPException(status_code=400, detail="请先扫描并同步")
    for d in _state.dynamics:
        if d.key == key:
            if row < 0 or row >= len(d.rows):
                raise HTTPException(status_code=400, detail="行索引超出范围")
            text = d.rows[row].get("显示名称") or d.rows[row].get("标题") or ""
            ok, resp = set_title_text(d.vmix_input_number, text, field)
            return {"ok": ok, "text": text, "resp": resp, "input": d.vmix_input_number}
    raise HTTPException(status_code=404, detail="未找到动态数据源")


@app.get("/api/status")
async def get_status():
    global _status
    live = fetch_live_status()
    if live is not None:
        _status = live
    return {"status": _status.to_dict()}


@app.get("/api/monitor")
def get_monitor():
    """直播监控快照（只读）：vMix 状态、推流编码日志、输出配置与系统资源。"""
    from core import live_monitor
    try:
        return live_monitor.snapshot()
    except Exception as e:  # 监控本身故障时也不影响主流程
        return {"connected": False, "error": str(e)[:200], "vmix": None, "stream": {"available": False},
                "output": None, "system": {}, "active_alerts": [], "alerts": []}


# ---------- 触发器助手（只读：罗列触发器内容 + AI 生成设置方法） ----------
class TriggerPlanRequest(BaseModel):
    text: str = ""


@app.get("/api/triggers/catalog")
async def triggers_catalog():
    """罗列 vMix 触发器全部内容：6 种触发条件、5 个字段、488 个函数、当前工程输入源与已配置触发器。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_catalog
    return await run_in_threadpool(trigger_catalog.catalog)


@app.post("/api/triggers/plan")
async def triggers_plan(req: TriggerPlanRequest):
    """自然语言 → 一套触发器设置方法；只读生成，不写入 vMix、不改预设。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_catalog
    return await run_in_threadpool(trigger_catalog.plan, req.text)


class TriggerDeployRequest(BaseModel):
    steps: list[dict] = []
    inputs: list[dict] = []
    mode: str = "by_input"
    scope_keys: list[str] = []
    confirm_wipe: bool = False
    preview: bool = False


class TriggerAuditRequest(BaseModel):
    context: str = ""


class TriggerLoadRequest(BaseModel):
    path: str = ""
    confirm: bool = False
    restore: bool = False


@app.get("/api/triggers/deploy/status")
async def triggers_deploy_status():
    """部署前状态：基准预设、当前推流/录制、已生成副本清单。只读。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_deploy
    return await run_in_threadpool(trigger_deploy.status)


@app.post("/api/triggers/deploy/copy")
async def triggers_deploy_copy(req: TriggerDeployRequest):
    """生成可部署预设副本（默认按源整批覆盖；preview=True 只预演删除清单）。不碰 vMix。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_deploy
    return await run_in_threadpool(trigger_deploy.build_copy, req.steps, req.inputs,
                                   True, req.mode, req.scope_keys, req.confirm_wipe, req.preview)


@app.get("/api/triggers/deploy/audit")
async def triggers_deploy_audit(save: bool = False):
    """确定性校对：save=true 时先备份并保存当前工程，再回读触发器、冲突与具体改法。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_deploy
    return await run_in_threadpool(trigger_deploy.audit, save)


@app.post("/api/triggers/deploy/audit_ai")
async def triggers_deploy_audit_ai(req: TriggerAuditRequest):
    """可选 AI 只读复核：基于校对结果解释冲突、给建议，不执行任何写入。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_deploy
    return await run_in_threadpool(trigger_deploy.audit_ai, req.context)


@app.post("/api/triggers/deploy/load")
async def triggers_deploy_load(req: TriggerLoadRequest):
    """载入副本（或恢复原预设）：必须 confirm=True，且录制/推流中直接拒绝。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_deploy
    return await run_in_threadpool(trigger_deploy.load_copy, req.path, req.confirm, req.restore)


@app.get("/api/triggers/deploy/verify")
async def triggers_deploy_verify():
    """回读校准：载入后核对当前预设里的触发器条数与台账指纹。只读。"""
    from fastapi.concurrency import run_in_threadpool
    from core import trigger_deploy
    return await run_in_threadpool(trigger_deploy.verify_load)


@app.post("/api/status/mock-toggle")
async def mock_toggle():
    global _status
    if _status.recording or _status.streaming:
        _status.recording = False
        _status.streaming = False
        _status.record_path = ""
        _status.stream_url = ""
        _status.preview = ""
        _status.program = ""
    else:
        _status.recording = True
        _status.streaming = True
        _status.record_path = "D:\\Records\\20261223\\live.mp4"
        _status.stream_url = "rtmp://live.example.com/live/stream"
        _status.preview = "背景"
        _status.program = "主背景"
    return {"status": _status.to_dict()}


# ---------- Stream Deck 动态源图标准实时刷新 ----------
# 视频 / 相机 / 叠画等画面会变化的源，后台按低帧率抓 vMix 当前帧并刷新按钮图标。
ICON_REFRESH_INTERVAL = 2.5
_icon_refresh_status = {
    "enabled": True, "interval": ICON_REFRESH_INTERVAL,
    "last_run": 0.0, "updated": 0, "failed": 0, "skipped": False, "reason": "",
    "audio_updated": 0, "audio_failed": 0,
}
_icon_refresh_lock = threading.Lock()
_icon_refresh_busy = False


def _icon_refresh_tick() -> None:
    global _icon_refresh_busy
    with _icon_refresh_lock:
        if _icon_refresh_busy:
            return
        _icon_refresh_busy = True
    t0 = time.time()
    try:
        from core.status_client import get_inputs
        res = sd_mcp.refresh_dynamic_icons(get_inputs() or [], audio_mixer.state())
        _icon_refresh_status.update({
            "last_run": time.time(),
            "updated": res.get("updated", 0),
            "failed": res.get("failed", 0),
            "skipped": bool(res.get("skipped")),
            "reason": res.get("reason", ""),
            "audio_updated": res.get("audio_updated", 0),
            "audio_failed": res.get("audio_failed", 0),
        })
        if time.time() - t0 > 5 or res.get("failed"):
            _sd_log(f"icon refresh slow/fail: {time.time() - t0:.1f}s {res}")
    except BaseException as e:
        _icon_refresh_status.update({
            "last_run": time.time(), "skipped": True, "reason": str(e)[:160],
        })
        _sd_log(f"icon refresh FAIL: {time.time() - t0:.1f}s {type(e).__name__}: {e}\n{traceback.format_exc()}")
    finally:
        with _icon_refresh_lock:
            _icon_refresh_busy = False


def _refresh_icons_soon() -> None:
    """Stream Deck 子菜单开关被按下后，稍等 vMix 状态落盘再刷新一次图标灯态。"""
    time.sleep(0.2)
    try:
        _icon_refresh_tick()
    except Exception:
        pass


def _icon_refresh_loop() -> None:
    while True:
        time.sleep(ICON_REFRESH_INTERVAL)
        try:
            _icon_refresh_tick()
        except BaseException as e:
            # 任何异常都不允许杀死后台刷新线程
            _sd_log(f"icon refresh loop caught {type(e).__name__}: {e}\n{traceback.format_exc()}")


threading.Thread(target=_icon_refresh_loop, daemon=True, name="sd-icon-refresh").start()


@app.get("/api/streamdeck/icon-refresh")
async def streamdeck_icon_refresh_status():
    return _icon_refresh_status


@app.post("/api/streamdeck/refresh-icons")
async def streamdeck_refresh_icons():
    """手动立即刷新一次动态源图标。"""
    from fastapi.concurrency import run_in_threadpool
    await run_in_threadpool(_icon_refresh_tick)
    return _icon_refresh_status


@app.get("/api/debug/threads")
async def debug_threads():
    """诊断用：返回所有工作线程当前堆栈，便于定位卡死。"""
    import sys
    out = {}
    for tid, frame in sys._current_frames().items():
        out[str(tid)] = "".join(traceback.format_stack(frame))[-2500:]
    return out


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8765)
