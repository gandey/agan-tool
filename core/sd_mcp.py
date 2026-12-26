"""Stream Deck MCP 客户端：通过 HTTP/SSE 控制 Stream Deck 桌面应用。

MCP 协议要点：
- 端点 POST http://127.0.0.1:29001/mcp，Transport=Streamable HTTP（响应为 SSE）。
- 先 initialize 拿 Mcp-Session-Id，再发 notifications/initialized。
- 所有业务工具都要 generation_id（由 generation_start 返回，JSON 字符串里取）。
- 响应是 SSE，需从 `data:` 行解析 JSON-RPC 消息。
- action_* 只能操作「当前显示的层」，写入前必须 profile_switch 到目标层。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from typing import Any

MCP_URL = "http://127.0.0.1:29001/mcp"
# 所有对 Stream Deck MCP 的读写必须串行：并发 generation 会互相打断（同步按钮会 500 / 图标丢失）
SD_MCP_LOCK = threading.RLock()
MCP_TIMEOUT = 8.0

# 目标：用户选择写入现有的 "vmix" profile（按设备名匹配）。
TARGET_PROFILE_NAME = "vmix"
VMIX_ACTION_TYPE = "com.vmix.shortcuts.shortcut"
# vMix 官方插件的 Shortcut 按钮必须在 vMix「设置→快捷方式」里手动 Find 绑定功能，
# 无法自动绑定；因此改用 Stream Deck 内置的「网站」动作，后台 GET 调 vMix Web API。
WEBSITE_ACTION_TYPE = "com.elgato.streamdeck.system.website"
VMIX_API = "http://127.0.0.1:8088/api/?"
# 写在 URL 里的标记：用于覆盖同步时识别本工具生成的按钮（settings 不允许自定义字段）
MANAGED_URL_TAG = "escaleta=1"
# Stream Deck 原生「创建文件夹」动作：放在根页上按一下会打开一个子页面（子菜单）
FOLDER_ACTION_TYPE = "com.elgato.streamdeck.profile.openchild"
# 音频子菜单开关：网站动作后台 GET 本地服务的切换接口；带此标记的是音频开关
AUDIO_TOGGLE_BASE = "http://127.0.0.1:8765/api/audio/toggle"
AUDIO_URL_TAG = "escaleta_audio=1"
# 子菜单里除自动生成的「返回上级」（位于 0,0）外的 4 个开关
AUDIO_CONTROLS = (
    {"kind": "bus", "bus": "M", "title": "M 路"},
    {"kind": "bus", "bus": "A", "title": "A 路"},
    {"kind": "bus", "bus": "B", "title": "B 路"},
    {"kind": "mute", "bus": "", "title": "静音"},
)
# 已下发的音频开关图标记忆：action_id -> (亮/灭, 图标路径)，状态未变时不重复写图标
_audio_icon_memory: dict[str, tuple[bool, str]] = {}
# 已下发的音频文件夹按钮（根页）图标记忆：action_id -> 图标路径（只写一次，用于旧图标自动换新）
_folder_icon_memory: dict[str, str] = {}


class SdMcpError(RuntimeError):
    pass


@contextmanager
def _mcp_lock(timeout: float = 25.0):
    """带超时的串行锁：避免某个异常会话把后续同步/刷新永久卡死。"""
    if not SD_MCP_LOCK.acquire(timeout=timeout):
        raise SdMcpError(f"Stream Deck MCP 正忙（等待超过 {timeout:g} 秒），请稍后重试")
    try:
        yield
    finally:
        SD_MCP_LOCK.release()


class SdMcpClient:
    """一次会话 = 一个 generation。用完即弃或复用实例。"""

    def __init__(self, url: str = MCP_URL):
        self.url = url
        self.session_id: str | None = None
        self.generation_id: str | None = None
        self._id = 0

    # ---------- 底层 ----------
    def _post(self, payload: dict) -> tuple[str | None, list[dict]]:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=MCP_TIMEOUT) as res:
                new_sid = res.headers.get("Mcp-Session-Id")
                deadline = time.monotonic() + MCP_TIMEOUT
                chunks: list[bytes] = []
                while True:
                    if time.monotonic() > deadline:
                        raise SdMcpError("MCP 响应超时（总时限 8 秒）")
                    chunk = res.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise SdMcpError(f"MCP HTTP {e.code}: {e.read().decode('utf-8','replace')[:200]}")
        except SdMcpError:
            raise
        except Exception as e:
            raise SdMcpError(f"无法连接 Stream Deck MCP: {e}")

        if new_sid:
            self.session_id = new_sid
        msgs: list[dict] = []
        for line in raw.splitlines():
            if line.startswith("data:"):
                try:
                    msgs.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    pass
        return new_sid, msgs

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _text_of(self, msgs: list[dict]) -> str:
        for m in msgs:
            if "result" in m and isinstance(m["result"], dict) and "content" in m["result"]:
                for c in m["result"]["content"]:
                    if c.get("type") == "text":
                        return c.get("text", "")
        # 错误
        for m in msgs:
            if "error" in m:
                raise SdMcpError(json.dumps(m["error"], ensure_ascii=False)[:300])
        return ""

    def call(self, name: str, arguments: dict) -> str:
        _, msgs = self._post({
            "jsonrpc": "2.0", "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })
        text = self._text_of(msgs)
        if text.startswith("error:") or "unknown_generation_id" in text:
            raise SdMcpError(text[:300])
        return text

    # ---------- 会话 ----------
    def start(self, task_description: str = "Sync selected vMix sources to Stream Deck buttons.") -> "SdMcpClient":
        self._post({
            "jsonrpc": "2.0", "id": self._next_id(), "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "Agan's Tool", "version": "1.0"},
            },
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        raw = self.call("generation_start", {"task_description": task_description})
        data = json.loads(raw)
        self.generation_id = data["generation_id"] if isinstance(data, dict) else str(data)
        return self

    def _g(self) -> str:
        if not self.generation_id:
            raise SdMcpError("generation 未初始化")
        return self.generation_id

    # ---------- 发现 ----------
    def device_list(self) -> list[dict]:
        return json.loads(self.call("device_list", {"generation_id": self._g()})).get("devices", [])

    def profile_list(self, device_id: str) -> list[dict]:
        return json.loads(self.call("profile_list", {
            "generation_id": self._g(), "device_id": device_id,
        })).get("profiles", [])

    def layer_list(self, profile_id: str) -> list[dict]:
        return json.loads(self.call("layer_list", {
            "generation_id": self._g(), "profile_id": profile_id,
        })).get("layers", [])

    def layer_actions(self, layer_id: str) -> list[dict]:
        return json.loads(self.call("layer_list_actions", {
            "generation_id": self._g(), "layer_id": layer_id,
        })).get("actions", [])

    def find_target(self) -> dict:
        """找到物理 Stream Deck 上名为 vmix 的 profile 及其主页面。"""
        devices = self.device_list()
        # 优先物理设备（排除 AI Stream Deck / MCP Deck）
        physical = [d for d in devices if d.get("type") == "Stream Deck"] or devices
        for dev in physical:
            for prof in self.profile_list(dev["id"]):
                if prof.get("name", "").lower() == TARGET_PROFILE_NAME.lower():
                    layers = self.layer_list(prof["id"])
                    # 主页面：is_pinned=False 且 page_index>=0，取第一个
                    main = next(
                        (l for l in layers if not l.get("is_pinned") and l.get("page_index", -1) >= 0),
                        layers[0] if layers else None,
                    )
                    if main:
                        return {
                            "device": dev, "profile": prof, "layer": main,
                            "columns": dev.get("button_layout", {}).get("columns", 5),
                            "rows": dev.get("button_layout", {}).get("rows", 3),
                        }
        raise SdMcpError(f"未找到名为 '{TARGET_PROFILE_NAME}' 的 profile")

    # ---------- 写入 ----------
    def switch_to(self, profile_id: str, layer_id: str) -> None:
        self.call("profile_switch", {
            "generation_id": self._g(), "profile_id": profile_id, "layer_id": layer_id,
        })
        time.sleep(0.3)

    def place(self, layer_id: str, col: int, row: int, title: str,
              action_type: str = VMIX_ACTION_TYPE, settings: dict | None = None) -> dict:
        args = {
            "generation_id": self._g(), "layer_id": layer_id,
            "col": col, "row": row, "action_type": action_type, "title": title,
        }
        if settings:
            args["settings"] = settings
        raw = self.call("action_place", args)
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"raw": raw}

    def delete(self, action_id: str) -> None:
        self.call("action_delete", {"generation_id": self._g(), "action_id": action_id})

    def set_title(self, action_id: str, title: str) -> None:
        self.call("action_set_title", {
            "generation_id": self._g(), "action_id": action_id, "title": title,
        })

    def set_icon(self, action_id: str, icon: str) -> None:
        """给按钮设置自定义图标（文件路径或 base64 数据 URI）。"""
        self.call("action_set_icon", {
            "generation_id": self._g(), "action_id": action_id, "icon": icon,
        })

    def settings_of(self, action_id: str) -> dict:
        """读取某个 action 的 settings（用于识别本工具同步的按钮）。"""
        try:
            raw = self.call("action_get_settings", {
                "generation_id": self._g(), "id": action_id,
            })
            data = json.loads(raw)
            return data.get("settings", {}) or {}
        except Exception:
            return {}


def _probe_unlocked() -> dict:
    """探测 MCP 连通性与目标 profile 概况（不写任何东西）。"""
    c = SdMcpClient().start("Inspect Stream Deck target profile for sync preview.")
    tgt = c.find_target()
    prof = tgt["profile"]
    layer = tgt["layer"]
    actions = c.layer_actions(layer["id"])
    vmix_buttons = [
        a for a in actions
        if a.get("uuid") == VMIX_ACTION_TYPE
        or (a.get("uuid") == WEBSITE_ACTION_TYPE
            and MANAGED_URL_TAG in str(c.settings_of(a["id"]).get("path", "")))
    ]
    return {
        "connected": True,
        "device": tgt["device"].get("name"),
        "profile": prof.get("name"),
        "profile_id": prof.get("id"),
        "layer_id": layer.get("id"),
        "columns": tgt["columns"],
        "rows": tgt["rows"],
        "total_actions": len(actions),
        "vmix_buttons": [
            {"id": a["id"], "title": a.get("title", ""), "col": a["col"], "row": a["row"]}
            for a in vmix_buttons
        ],
    }


def probe() -> dict:
    """串行入口：与同步/图标刷新互斥，避免只读探测也开并发 generation。"""
    with _mcp_lock():
        return _probe_unlocked()


# 本工具写入的按钮会在 settings 里带上这个标记，便于精确覆盖
MANAGED_FLAG = "escaleta_managed"


def _is_managed(c: SdMcpClient, action: dict) -> bool:
    """判断一个按钮是否由本工具同步产生。

    两类一律视为"上次同步留下的"：
    1. 内置「网站」动作且 URL 带 escaleta=1 标记（当前版本，后台调 vMix Web API）
    2. 早期版本写入的 vMix Shortcut 空壳按钮（settings 带 escaleta_managed，或标题为纯数字）
    其余按钮（用户手动配置的 Shortcut、Audio 表、profile 切换等）一律保留。
    """
    uuid = action.get("uuid")
    if uuid == FOLDER_ACTION_TYPE:
        return _folder_is_managed(c, action)
    settings = c.settings_of(action["id"])
    if uuid == WEBSITE_ACTION_TYPE:
        return MANAGED_URL_TAG in str(settings.get("path", ""))
    if uuid != VMIX_ACTION_TYPE:
        return False
    if settings.get(MANAGED_FLAG):
        return True
    return str(action.get("title", "")).strip().isdigit()


def _tw(s: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def _button_title(label: str) -> str:
    """把源名称折成最多两行，优先在空格/连字符处断开；不使用数字编号。"""
    text = (label or "").strip()
    if not text:
        return ""
    if _tw(text) <= 10:
        return text
    # 找最靠后的合法分隔符断行，避免把英文单词从中间劈开
    cut = -1
    for i, ch in enumerate(text):
        if ch in " -_." and 0 < _tw(text[:i]) <= 10:
            cut = i
    if cut > 0:
        first = text[:cut].rstrip(" -_.")
        rest = text[cut + 1:].lstrip(" -_.")
    else:
        n, w = 0, 0
        for ch in text:
            cw = 2 if ord(ch) > 127 else 1
            if w + cw > 10:
                break
            n += 1
            w += cw
        first, rest = text[:n], text[n:]
    if _tw(rest) > 10:
        n, w = 0, 0
        for ch in rest:
            cw = 2 if ord(ch) > 127 else 1
            if w + cw > 9:
                break
            n += 1
            w += cw
        rest = rest[:n] + "…"
    return (first + "\n" + rest).strip() if rest else first


def _button_url(src: dict) -> tuple[str, str]:
    """根据按钮配置生成后台 GET 的 URL 与动作类型。

    - cut：直接切到输出 PGM
    - preview：只送入预切 PVW
    - macro：GET 本地服务执行整条 UTC 宏（带 escaleta=1 标记便于覆盖识别）
    """
    number = str(src.get("number", "")).strip()
    sd_act = src.get("sd_action") or {}
    if not isinstance(sd_act, dict):
        sd_act = {"type": str(sd_act)}
    atype = str(sd_act.get("type") or "cut")
    macro_id = str(sd_act.get("macro_id") or src.get("macro_id") or "").strip()
    if atype == "macro" or macro_id:
        return f"http://127.0.0.1:8765/api/utc/macros/{macro_id}/run?{MANAGED_URL_TAG}&Macro={macro_id}", "macro"
    if atype == "preview":
        return f"{VMIX_API}Function=PreviewInput&Input={number}&{MANAGED_URL_TAG}", "preview"
    return f"{VMIX_API}Function=Cut&Input={number}&{MANAGED_URL_TAG}", "cut"


def _audio_toggle_url(source_key: str, kind: str, bus: str = "") -> str:
    """音频子菜单开关按钮的 URL：Stream Deck 后台 GET 本地切换接口（带覆盖识别标记）。"""
    q = [("key", str(source_key)), ("kind", str(kind))]
    if bus:
        q.append(("bus", str(bus)))
    return f"{AUDIO_TOGGLE_BASE}?{urllib.parse.urlencode(q)}&{MANAGED_URL_TAG}&{AUDIO_URL_TAG}"


def _folder_is_managed(c: SdMcpClient, action: dict) -> bool:
    """判断一个文件夹按钮是否由本工具同步产生：看其子页面是否含有音频开关。

    子页面没有显示在设备上时，`settings_of(子动作)` 读不到 URL（返回空），
    因此不能靠 URL 标记识别，改按子动作的「类型 + 标题」判断：
    网页动作、标题正好是 M 路 / A 路 / B 路 / 静音（本工具创建音频文件夹时写下）。
    """
    try:
        layer_id = str(c.settings_of(action["id"]).get("ProfileUUID") or "")
        if not layer_id:
            return False
        wanted = {ctl["title"] for ctl in AUDIO_CONTROLS}
        found = {ch.get("title") for ch in c.layer_actions(layer_id)
                 if ch.get("uuid") == WEBSITE_ACTION_TYPE}
        return wanted.issubset(found)
    except Exception:
        return False


def _place_audio_folder(c: SdMcpClient, prof: dict, root_layer_id: str, cols: int,
                        col: int, row: int, src: dict, label: str) -> dict:
    """在根页放一个音频文件夹按钮（按一下打开子菜单），并在子页面放入 M/A/B 与静音开关。

    子页面由 Stream Deck 自动创建，并在 (0,0) 自动放好「返回上级」键；其余位置放 4 个开关：
    网站动作 → 后台 GET 本地 `/api/audio/toggle`，按当前状态取反；图标按亮/灭两态绘制。
    """
    number = str(src.get("number", "")).strip()
    src_key = str(src.get("key") or number).strip()
    title = _button_title(label)
    entry: dict[str, Any] = {
        "kind": "audio", "number": number, "title": label, "ok": False,
        "action": "audio", "key_title": title, "col": col, "row": row, "controls": [],
    }
    switched = False
    try:
        res = c.place(root_layer_id, col, row, title=title, action_type=FOLDER_ACTION_TYPE)
        folder_id = res.get("id") if isinstance(res, dict) else None
        if not folder_id:
            found = next((a for a in c.layer_actions(root_layer_id)
                          if a.get("col") == col and a.get("row") == row
                          and a.get("uuid") == FOLDER_ACTION_TYPE), None)
            folder_id = found.get("id") if found else None
        if not folder_id:
            entry["reason"] = "文件夹按钮写入失败"
            return entry

        # 文件夹图标：统一的麦克风图标（蓝底白色麦克风，与子菜单开关图形一致）
        icon_ok = False
        try:
            from core.audio_icons import audio_folder_icon
            icon_path = audio_folder_icon()
            c.set_icon(folder_id, str(icon_path))
            _folder_icon_memory[folder_id] = str(icon_path)
            icon_ok = True
        except Exception:
            icon_ok = False
        entry["icon"] = icon_ok

        # 子页面 id 由应用写入文件夹动作的 ProfileUUID
        folder_layer = ""
        for _ in range(8):
            folder_layer = str(c.settings_of(folder_id).get("ProfileUUID") or "")
            if folder_layer:
                break
            time.sleep(0.2)
        if not folder_layer:
            entry["reason"] = "文件夹子页面创建失败"
            return entry

        # 当前状态用来决定每个开关初始亮/灭
        from core import audio_mixer
        snap = audio_mixer.state()
        live = next((s for s in snap.get("sources", [])
                     if src_key and s.get("key") == src_key), None) or \
               next((s for s in snap.get("sources", []) if s.get("number") == number), None) or {}
        cur_src = {**src, **live}

        c.call("profile_switch", {"generation_id": c._g(), "profile_id": prof["id"], "layer_id": folder_layer})
        switched = True
        time.sleep(0.35)

        from core.audio_icons import audio_toggle_icon
        ok_count = 0
        for i, ctl in enumerate(AUDIO_CONTROLS):
            pos = i + 1  # (0,0) 是应用自动生成的「返回上级」键
            cc = pos % max(1, cols)
            cr = pos // max(1, cols)
            kind, bus = ctl["kind"], ctl["bus"]
            on = (bus in (cur_src.get("buses") or [])) if kind == "bus" else bool(cur_src.get("muted"))
            url = _audio_toggle_url(src_key, kind, bus)
            cid = None
            try:
                r = c.place(folder_layer, cc, cr, title=ctl["title"], action_type=WEBSITE_ACTION_TYPE,
                            settings={"path": url, "openInBrowser": False})
                cid = r.get("id") if isinstance(r, dict) else None
                if not cid:
                    found = next((a for a in c.layer_actions(folder_layer)
                                  if a.get("col") == cc and a.get("row") == cr
                                  and a.get("uuid") == WEBSITE_ACTION_TYPE), None)
                    cid = found.get("id") if found else None
            except Exception:
                cid = None
            child_icon_ok = False
            if cid:
                try:
                    icon_path = audio_toggle_icon(src_key, kind, bus, on)
                    c.set_icon(cid, str(icon_path))
                    _audio_icon_memory[cid] = (on, str(icon_path))
                    child_icon_ok = True
                except Exception:
                    child_icon_ok = False
                ok_count += 1
            entry["controls"].append({
                "kind": kind, "bus": bus, "title": ctl["title"], "action_id": cid,
                "url": url, "on": on, "icon": child_icon_ok, "ok": bool(cid),
            })
            time.sleep(0.3)
        entry["ok"] = ok_count == len(AUDIO_CONTROLS)
        if not entry["ok"]:
            entry["reason"] = f"只写入了 {ok_count}/{len(AUDIO_CONTROLS)} 个开关"
        return entry
    except Exception as e:
        entry["reason"] = str(e)[:120]
        return entry
    finally:
        if switched:
            try:
                c.call("profile_switch", {"generation_id": c._g(), "profile_id": prof["id"], "layer_id": root_layer_id})
                time.sleep(0.35)
            except Exception:
                pass


def _sync_buttons_unlocked(sources: list[dict], replace: bool = True) -> dict:
    """把勾选的 vMix 源写成 Stream Deck 上可直接切源的按钮。

    用内置「网站」动作 + 后台 GET 调用 vMix Web API（Function=Cut&Input=N），
    不再依赖 vMix 里手动绑定的 StreamDeckButtonUp 快捷键。
    按钮标题写源名称（不含扩展名/纯数字编号），图标取 vMix 源当前帧预览。
    音频项（kind=audio）写成原生「文件夹」按钮：按一下打开子菜单，内含 M/A/B 与静音 4 个开关。
    每次同步都是完整覆盖：先删掉全部"上次同步的按钮"（含多余的），
    再按本次勾选的源重新写入。用户手动配置的其它按钮完整保留。
    """
    if not sources:
        raise SdMcpError("没有勾选任何源")

    c = SdMcpClient().start("Replace synced vMix sources as Stream Deck shortcut buttons.")
    tgt = c.find_target()
    prof, layer = tgt["profile"], tgt["layer"]
    cols, rows = tgt["columns"], tgt["rows"]
    layer_id = layer["id"]
    c.switch_to(prof["id"], layer_id)
    time.sleep(0.3)

    # 1) 删除上次同步的全部按钮（覆盖），逐条删除并留足异步刷新时间
    actions = c.layer_actions(layer_id)
    managed = [a for a in actions if _is_managed(c, a)]
    deleted = 0
    for a in managed:
        try:
            c.delete(a["id"])
            deleted += 1
        except Exception:
            pass
        time.sleep(0.35)
    _audio_icon_memory.clear()  # 旧开关的图标记忆已随按钮删除作废
    _folder_icon_memory.clear()  # 旧音频文件夹按钮的图标记忆同样作废
    time.sleep(0.5)
    actions = c.layer_actions(layer_id)

    # 2) 在空位按勾选顺序重新写入
    occupied = {(a["col"], a["row"]) for a in actions}
    free = [(col, row) for row in range(rows) for col in range(cols)
            if (col, row) not in occupied]

    written = []
    for idx, src in enumerate(sources):
        number = str(src.get("number", "")).strip()
        from core.icon_source import clean_title
        label = clean_title(src.get("title", "")) or (f"音频{number}" if src.get("kind") == "audio" else f"输入{number}")
        if idx >= len(free):
            written.append({"number": number, "title": label, "ok": False,
                            "reason": "Stream Deck 页面无空位"})
            continue
        col, row = free[idx]
        if src.get("kind") == "audio":
            # 音频源：文件夹按钮 + 子菜单（M/A/B、静音开关）
            written.append(_place_audio_folder(c, prof, layer_id, cols, col, row, src, label))
            time.sleep(0.35)
            continue
        title = _button_title(label)
        # 后台 GET：按配置切输出 / 切预切
        url, atype = _button_url(src)
        try:
            res = c.place(layer_id, col, row, title=title,
                          action_type=WEBSITE_ACTION_TYPE,
                          settings={"path": url, "openInBrowser": False})
            action_id = res.get("id") if isinstance(res, dict) else None
            if not action_id:
                new_action = next(
                    (a for a in c.layer_actions(layer_id)
                     if a.get("col") == col and a.get("row") == row and a.get("uuid") == WEBSITE_ACTION_TYPE),
                    None,
                )
                action_id = new_action.get("id") if new_action else None
            icon_ok = False
            if action_id:
                try:
                    from core.icon_source import icon_for_source
                    icon_path = icon_for_source(src)
                    if icon_path:
                        c.set_icon(action_id, str(icon_path))
                        icon_ok = True
                except Exception:
                    icon_ok = False
            written.append({"number": number, "title": label, "ok": True,
                            "key_title": title, "icon": icon_ok, "action": atype,
                            "url": url, "col": col, "row": row})
            time.sleep(0.35)
        except Exception as e:
            written.append({"number": number, "title": label, "ok": False, "reason": str(e)[:120]})

    return {
        "device": tgt["device"].get("name"),
        "profile": prof.get("name"),
        "layer_id": layer_id,
        "replace": replace,
        "deleted": deleted,
        "written": written,
        "success": sum(1 for w in written if w["ok"]),
        "total": len(sources),
    }


def sync_buttons(sources: list[dict], replace: bool = True) -> dict:
    """串行入口：与图标自动刷新互斥，避免并发 generation 互相打断。"""
    with _mcp_lock():
        return _sync_buttons_unlocked(sources, replace=replace)


def managed_button_map(c: SdMcpClient, layer_id: str) -> dict[str, str]:
    """返回 vMix 输入编号 -> Stream Deck action_id（仅本工具管理的按钮）。"""
    result: dict[str, str] = {}
    for a in c.layer_actions(layer_id):
        if a.get("uuid") != WEBSITE_ACTION_TYPE:
            continue
        s = c.settings_of(a["id"])
        path = str(s.get("path", ""))
        if MANAGED_URL_TAG not in path:
            continue
        m = re.search(r"Input=(\d+)", path)
        if m:
            result[m.group(1)] = a["id"]
    return result


def _refresh_audio_icons_unlocked(c: SdMcpClient, layer_id: str, audio_snap: dict) -> tuple[int, int]:
    """刷新「当前显示中的页面」里音频开关的亮/灭图标。

    Stream Deck MCP 只允许对设备正在显示的层读写，所以本函数只处理 ctx 当前层：
    用户按开某路音频的子菜单后（该文件夹页被显示），这里把 4 个开关按 vMix 实际状态点亮/熄灭。
    """
    from core.audio_icons import audio_toggle_icon

    src_map: dict[str, dict] = {}
    for s in audio_snap.get("sources") or []:
        for ident in (s.get("key"), s.get("number")):
            if ident:
                src_map[str(ident)] = s
    updated = failed = 0
    try:
        children = c.layer_actions(layer_id)
    except Exception:
        return 0, 0
    for ch in children:
        if ch.get("uuid") != WEBSITE_ACTION_TYPE:
            continue
        try:
            path = str(c.settings_of(ch["id"]).get("path", ""))
        except Exception:
            continue
        if AUDIO_URL_TAG not in path:
            continue
        q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
        src_key = (q.get("key") or [""])[0]
        kind = (q.get("kind") or [""])[0].lower()
        bus = (q.get("bus") or [""])[0].upper()
        src = src_map.get(src_key)
        if not src:
            continue
        if kind == "bus" and bus in ("M", "A", "B"):
            on = bus in (src.get("buses") or [])
        elif kind == "mute":
            on = bool(src.get("muted"))
        else:
            continue
        try:
            icon_path = str(audio_toggle_icon(src_key, kind, bus, on))
        except Exception:
            failed += 1
            continue
        if _audio_icon_memory.get(ch["id"]) == (on, icon_path):
            continue
        try:
            c.set_icon(ch["id"], icon_path)
            _audio_icon_memory[ch["id"]] = (on, icon_path)
            updated += 1
        except Exception:
            failed += 1
    return updated, failed


def _refresh_audio_folder_icons_unlocked(c: SdMcpClient, layer_id: str) -> tuple[int, int]:
    """根页上：把本工具同步的音频文件夹按钮图标统一成麦克风（旧版同步的波形图标自动换掉）。

    每个按钮只写一次（_folder_icon_memory 记已下发的图标路径），之后刷新零开销。
    """
    from core.audio_icons import audio_folder_icon

    try:
        icon = str(audio_folder_icon())
        actions = c.layer_actions(layer_id)
    except Exception:
        return 0, 0
    updated = failed = 0
    for a in actions:
        if a.get("uuid") != FOLDER_ACTION_TYPE:
            continue
        aid = a.get("id")
        if not aid or _folder_icon_memory.get(aid) == icon:
            continue
        try:
            if not _is_managed(c, a):
                continue
            c.set_icon(aid, icon)
            _folder_icon_memory[aid] = icon
            updated += 1
        except Exception:
            failed += 1
    return updated, failed


def _refresh_dynamic_icons_unlocked(sources: list[dict], audio_snap: dict | None = None) -> dict:
    """抓 vMix 动态源当前帧刷新 Stream Deck 图标（准实时预览），并刷新音频子菜单开关灯态。

    - 动态画面：仅在目标 profile 根页正被设备显示时写入，不打断用户查看其它页面；
    - 音频开关：当设备正显示某路音频的子菜单页时，按 vMix 实际状态点亮/熄灭开关图标。
    """
    from core.icon_source import icon_for_source, is_dynamic_source

    dyn = [s for s in sources if is_dynamic_source(s)]
    audio_on = bool(audio_snap and audio_snap.get("connected"))
    if not dyn and not audio_on:
        return {"skipped": True, "reason": "no_dynamic_sources", "updated": 0, "total": 0,
                "audio_updated": 0, "audio_failed": 0}
    try:
        c = SdMcpClient().start("Refresh live vMix preview icons on Stream Deck.")
        tgt = c.find_target()
        ctx = json.loads(c.call("app_get_context", {"generation_id": c._g()}))
        active_layer = str((ctx.get("layer") or {}).get("id") or "")
        active_prof = str((ctx.get("profile") or {}).get("id") or "")
        updated, failed = 0, 0
        reason = ""
        if dyn:
            if active_layer != tgt["layer"]["id"]:
                reason = "target_layer_not_displayed"
            else:
                bmap = managed_button_map(c, tgt["layer"]["id"])
                for src in dyn:
                    aid = bmap.get(str(src.get("number", "")))
                    if not aid:
                        continue
                    icon = icon_for_source(src)
                    if not icon:
                        failed += 1
                        continue
                    try:
                        c.set_icon(aid, str(icon))
                        updated += 1
                    except Exception:
                        failed += 1
        audio_updated = audio_failed = 0
        if audio_on and active_prof == str(tgt["profile"]["id"]):
            # 正在显示某个子页面（不是根页）：刷新 4 个开关的亮/灭图标；
            # 正在显示根页：顺手把音频文件夹按钮的图标换成麦克风（旧图标自动升级）
            if active_layer and active_layer != tgt["layer"]["id"]:
                audio_updated, audio_failed = _refresh_audio_icons_unlocked(c, active_layer, audio_snap)
            elif active_layer == tgt["layer"]["id"]:
                audio_updated, audio_failed = _refresh_audio_folder_icons_unlocked(c, active_layer)
        did_work = bool(updated or audio_updated or audio_failed)
        return {
            "skipped": (not did_work) and (bool(reason) or not dyn or (audio_on and active_layer == tgt["layer"]["id"])),
            "reason": reason or ("" if (dyn or audio_on) else "no_dynamic_sources"),
            "updated": updated,
            "failed": failed + audio_failed,
            "total": len(dyn),
            "audio_updated": audio_updated,
            "audio_failed": audio_failed,
        }
    except Exception as e:
        return {"skipped": True, "reason": str(e)[:160], "updated": 0, "total": len(dyn),
                "audio_updated": 0, "audio_failed": 0}


def refresh_dynamic_icons(sources: list[dict], audio_snap: dict | None = None) -> dict:
    """串行入口：与按钮同步互斥。"""
    with _mcp_lock():
        return _refresh_dynamic_icons_unlocked(sources, audio_snap)
