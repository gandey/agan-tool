"""音频面板：读取 vMix 里所有带音频的输入（总线 / 音量 / 静音 / 播放状态），并下发音频控制。

- 只操作 vMix 公开 HTTP API（127.0.0.1:8088/api），不写任何本地文件；
- 总线开关：M / A / B 三路各自独立（电灯开关），互不牵连，允许三路全撤
  （三路都没接 = 该输入不出声，vMix 本身支持）；静音独立切换；
- 每次控制后回读一次最新状态，前端整块重绘，保证画面与实际一致；
- `toggle()` 给 Stream Deck 子菜单开关用：按当前状态取反（M/A/B 接入或撤出、静音或取消静音），
  不需要播放 / 暂停 / 重播这类播放控制。
"""
from __future__ import annotations

import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

API_BASE = "http://127.0.0.1:8088"
ALL_BUSES = ("M", "A", "B")
# 这些类型的输入即使当前没有接入任何总线，也列在音频面板里（方便重新接回）
AUDIO_TYPES = {"AudioFile", "AudioList", "Video", "VideoList", "VideoDelay"}


class AudioError(ValueError):
    pass


def _fetch_root() -> ET.Element | None:
    try:
        with urllib.request.urlopen(API_BASE + "/api", timeout=3) as r:
            xml = r.read().decode("utf-8", "replace")
        return ET.fromstring(xml)
    except Exception:
        return None


def _send(function: str, params: dict) -> tuple[bool, str]:
    q = {"Function": function}
    q.update({k: str(v) for k, v in params.items()})
    url = API_BASE + "/api/?" + urllib.parse.urlencode(q)
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            return True, r.read().decode("utf-8", "replace")[:200]
    except Exception as e:
        return False, str(e)


def state() -> dict:
    """当前音频快照：总线状态 + 所有带音频的输入（含 vMix 输入 key，供 Stream Deck 按钮定位）。"""
    root = _fetch_root()
    if root is None:
        return {"connected": False, "sources": [], "buses": {}, "active": "", "preview": ""}

    title_by_num: dict[str, str] = {}
    sources: list[dict] = []
    for inp in root.findall("./inputs/input"):
        num = inp.get("number", "")
        title = inp.get("title", "")
        typ = inp.get("type", "")
        title_by_num[num] = title
        buses = [b for b in (inp.get("audiobusses") or "").split(",") if b]
        if not buses and typ not in AUDIO_TYPES:
            continue
        try:
            vol = max(0, min(100, int(float(inp.get("volume") or 100))))
        except (TypeError, ValueError):
            vol = 100
        sources.append({
            "number": num,
            "key": inp.get("key", ""),
            "title": title,
            "type": typ,
            "buses": [b for b in ALL_BUSES if b in buses],
            "muted": inp.get("muted", "") == "True",
            "volume": vol,
            "state": inp.get("state", ""),
        })

    active_num = (root.findtext("active") or "").strip()
    preview_num = (root.findtext("preview") or "").strip()
    for s in sources:
        s["on_air"] = s["number"] == active_num

    buses: dict[str, dict] = {}
    audio_el = root.find("./audio")
    if audio_el is not None:
        for tag, key in (("master", "M"), ("busA", "A"), ("busB", "B")):
            el = audio_el.find(tag)
            if el is not None:
                buses[key] = {"volume": el.get("volume", ""), "muted": el.get("muted", "") == "True"}
    return {
        "connected": True,
        "sources": sources,
        "buses": buses,
        "active": title_by_num.get(active_num, ""),
        "preview": title_by_num.get(preview_num, ""),
    }


def _find(sources: list[dict], ident: str) -> dict | None:
    key = str(ident or "").strip()
    if not key:
        return None
    for s in sources:
        if key in (s.get("key"), s.get("number"), s.get("title")):
            return s
    return None


def control(req: dict) -> dict:
    """执行一条音频控制：{action: bus|volume|mute, input: key/编号/标题, ...}。"""
    snap = state()
    if not snap["connected"]:
        raise AudioError("vMix 未连接（检查 127.0.0.1:8088 的 Web Controller）")
    action = str(req.get("action") or "")
    src = _find(snap["sources"], req.get("input"))
    if src is None:
        raise AudioError("找不到这个音频源（可能刚被删除，已刷新列表）")
    title = src["title"]

    if action == "bus":
        bus = str(req.get("bus") or "").upper()
        if bus not in ALL_BUSES:
            raise AudioError(f"未知总线：{bus or '(空)'}")
        on = bool(req.get("on"))
        cur = list(src["buses"])
        if on:
            fn, params = "AudioBusOn", {"Input": title, "Value": bus}
        else:
            if bus not in cur:
                return {"ok": True, "resp": "该路本来就没接", "state": snap}
            fn, params = "AudioBusOff", {"Input": title, "Value": bus}
    elif action == "volume":
        try:
            v = max(0, min(100, int(float(req.get("value")))))
        except (TypeError, ValueError):
            raise AudioError("音量必须是 0–100 的整数")
        fn, params = "SetVolume", {"Input": title, "Value": v}
    elif action == "mute":
        on = bool(req.get("on"))
        fn, params = ("AudioOff" if on else "AudioOn"), {"Input": title}
    else:
        raise AudioError(f"未知音频操作：{action or '(空)'}")

    ok, resp = _send(fn, params)
    if not ok:
        raise AudioError(f"vMix 未接受命令 {fn}：{resp}")
    return {"ok": True, "resp": resp, "state": state()}


def toggle(ident: str, kind: str, bus: str = "") -> dict:
    """把某路音频的一个开关取反（Stream Deck 子菜单的「电灯开关」）。

    kind = "bus"  ：bus 为 M / A / B，接入了就撤出、没接就接入（三路各自独立，可全撤）；
    kind = "mute" ：已静音就取消静音、未静音就静音。
    返回 {"ok", "on": 操作后的状态, "title", "source": 该源最新快照, "state": 完整快照}。
    """
    snap = state()
    if not snap["connected"]:
        raise AudioError("vMix 未连接（检查 127.0.0.1:8088 的 Web Controller）")
    src = _find(snap["sources"], ident)
    if src is None:
        raise AudioError("找不到这个音频源（可能刚被删除）")
    title = src["title"]
    kind = str(kind or "").strip().lower()

    if kind == "bus":
        b = str(bus or "").strip().upper()
        if b not in ALL_BUSES:
            raise AudioError(f"未知总线：{b or '(空)'}")
        cur = list(src["buses"])
        if b in cur:
            fn, params, new_on = "AudioBusOff", {"Input": title, "Value": b}, False
        else:
            fn, params, new_on = "AudioBusOn", {"Input": title, "Value": b}, True
    elif kind == "mute":
        new_on = not src["muted"]
        fn, params = ("AudioOff" if new_on else "AudioOn"), {"Input": title}
    else:
        raise AudioError(f"未知开关类型：{kind or '(空)'}")

    ok, resp = _send(fn, params)
    if not ok:
        raise AudioError(f"vMix 未接受命令 {fn}：{resp}")
    fresh = state()
    now = _find(fresh["sources"], src.get("key") or src.get("number")) or {}
    return {"ok": True, "on": new_on, "title": title, "source": now, "state": fresh}
