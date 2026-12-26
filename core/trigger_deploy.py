"""触发器一键部署：按源整批覆盖 / 全工程覆盖 + 冲突验证 + 确定性校对 + 回读校准。

这是本工具里唯一会真正写入 vMix 的入口（OpenPreset 载入副本、SavePreset 校对前保存）。

安全边界：
- 只替换副本里 <Input> 标签的 Triggers 属性，其它字节原样复制；基准文件另做备份。
- 副本以 vMix 最近自动保存的 last.vmix 与当前打开预设里较新的一份为基准。
- 载入副本 = 重开整个工程：必须 confirm=True、副本必须在本工具生成的清单内、
  且检测到正在录制/推流时直接拒绝。
- 台账 config/deploy_copies.json 仅用于标注「哪几条是上次工作台部署的」，
  不参与删除判定；覆盖按选定的输入源整批接管。
"""
from __future__ import annotations

import html as _html
import json
import re
import shutil
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PRESET_DIR = Path.home() / "Documents" / "vMixSocial"
LAST_PRESET = Path.home() / "AppData" / "Roaming" / "last.vmix"
BACKUP_DIR = BASE / "_preset_backups"
STATE_PATH = BASE / "config" / "deploy_copies.json"
VMIX_API = "http://127.0.0.1:8088/api"
COPY_TAG = "_触发器副本_"
ZERO_KEY = "00000000-0000-0000-0000-000000000000"

_INPUT_TAG_RE = re.compile(r"<Input\b[^>]*>")
_TRIGGERS_ATTR_RE = re.compile(r'\bTriggers="[^"]*"')
_NODE_RE = re.compile(r"<InputTrigger>.*?</InputTrigger>", re.S)
_ARRAY_RE = re.compile(r"(<ArrayOfInputTrigger[^>]*?)(?:\s*/>|>(.*?)</ArrayOfInputTrigger>)", re.S)
_TRANSITION_FNS = {"Cut", "Fade", "Zoom", "Merge", "FadeToBlack", "FadeFromBlack", "ZoomIn", "ZoomOut"}
_COMPLETION_TYPES = {"Video", "List", "Photo", "PowerPoint", "PPT", "Images", "VideoList"}


# --------------------------------------------------------------------------
# 状态与清单
# --------------------------------------------------------------------------
def _load_state() -> dict:
    try:
        if STATE_PATH.is_file():
            d = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("copies"), list):
                if not isinstance(d.get("managed"), dict):
                    d["managed"] = {}
                return d
    except Exception:
        pass
    return {"copies": [], "managed": {}}


def _save_state(st: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _vmix_status_xml() -> str:
    with urllib.request.urlopen(VMIX_API, timeout=3) as r:
        return r.read().decode("utf-8", "replace")


def _current_preset() -> str:
    try:
        m = re.search(r"<preset>([^<]*)</preset>", _vmix_status_xml(), re.I)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def _live_flags() -> dict:
    out = {"recording": False, "streaming": False}
    try:
        xml = _vmix_status_xml()
        for k in out:
            m = re.search(rf"<{k}>([^<]*)</{k}>", xml, re.I)
            if m:
                out[k] = m.group(1).strip().lower() == "true"
    except Exception:
        pass
    return out


def base_preset() -> dict:
    """选基准文件：last.vmix 与当前打开预设里较新的一份（含内存中的最新状态）。"""
    candidates = []
    if LAST_PRESET.is_file():
        candidates.append({"path": str(LAST_PRESET), "name": LAST_PRESET.name,
                           "mtime": LAST_PRESET.stat().st_mtime, "kind": "last"})
    cur = _current_preset()
    p = Path(cur) if cur else None
    if p and p.is_file():
        candidates.append({"path": str(p), "name": p.name, "mtime": p.stat().st_mtime, "kind": "disk"})
    if not candidates:
        return {"ok": False, "error": "找不到可用的 vMix 预设文件"}
    base = max(candidates, key=lambda x: x["mtime"])
    base["reason"] = ("vMix 最近自动保存状态（含当前已加的触发器与输入状态）"
                      if base["kind"] == "last" else "当前打开的预设文件")
    base["ok"] = True
    return base


def save_current_preset() -> dict:
    """点校对/AI 复核前，把 vMix 内存状态写回当前打开的预设文件（先备份原文件）。

    只保存，不切换工程，不重置画面；保存是异步的，轮询等待落盘后再返回。
    """
    cur = _current_preset()
    if not cur:
        return {"ok": False, "saved": False, "reason": "vMix 未报告当前打开的预设路径"}
    p = Path(cur)
    if not p.is_file():
        return {"ok": False, "saved": False, "reason": f"当前预设文件不存在：{cur}", "path": str(p)}
    try:
        before = p.stat()
        before_mtime, before_size = before.st_mtime, before.st_size
    except OSError as e:
        return {"ok": False, "saved": False, "reason": f"读不到当前预设文件：{e}", "path": str(p)}
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = BACKUP_DIR / f"{p.name}.{ts}.preaudit.bak.vmix"
    try:
        shutil.copy2(p, backup)
        url = f"{VMIX_API}?Function=SavePreset&Value={urllib.parse.quote(str(p))}"
        with urllib.request.urlopen(url, timeout=8) as resp:
            api_status = resp.status
    except Exception as e:
        return {"ok": False, "saved": False, "reason": f"保存当前工程失败：{str(e)[:200]}",
                "path": str(p), "backup": str(backup) if backup.is_file() else ""}
    changed = False
    for _ in range(12):
        time.sleep(0.2)
        try:
            now = p.stat()
            if now.st_mtime > before_mtime or now.st_size != before_size:
                changed = True
                break
        except OSError:
            pass
    return {
        "ok": True, "saved": True, "path": str(p), "name": p.name,
        "backup": str(backup), "changed": changed, "api_status": api_status,
        "note": ("已保存当前工程并等待落盘" if changed else
                 "已向 vMix 发出保存指令（内容与磁盘一致，未产生新写入）"),
    }


def status() -> dict:
    st = _load_state()
    live = _live_flags()
    # 顺手同步当前输入源的名称历史（VideoList 换片会改 API 里的 title）
    try:
        from core import trigger_catalog
        inputs = trigger_catalog._api_inputs(ET.fromstring(_vmix_status_xml()))
        sync_input_aliases(inputs)
    except Exception:
        pass
    return {
        "ok": True,
        "base": base_preset(),
        "current_preset": _current_preset(),
        "live": live,
        "safe_to_load": not (live["recording"] or live["streaming"]),
        "copies": st["copies"][-10:][::-1],
        "last_copy": st["copies"][-1] if st["copies"] and st["copies"][-1].get("changes") else None,
        "managed_count": sum(len(v) for v in st["managed"].values() if isinstance(v, list)),
        "managed": st["managed"],
        "input_aliases": st.get("input_aliases", {}),
    }


# --------------------------------------------------------------------------
# 输入源名称历史台账（列表视频换片后按 Key / 编号稳定对应）
# --------------------------------------------------------------------------
def _preset_input_titles(path: str) -> dict[str, dict]:
    """从预设文件读取每个输入稳定的 Title / OriginalTitle（不受列表当前片名影响）。"""
    if not path:
        return {}
    try:
        p = Path(path)
        if not p.is_file():
            return {}
        out: dict[str, dict] = {}
        for m in _INPUT_TAG_RE.finditer(p.read_text(encoding="utf-8")):
            tag = m.group(0)
            km = re.search(r'\bKey="([^"]*)"', tag)
            if not km:
                continue
            tm = re.search(r'\bTitle="([^"]*)"', tag)
            om = re.search(r'\bOriginalTitle="([^"]*)"', tag)
            out[km.group(1)] = {
                "preset_title": _html.unescape(tm.group(1)) if tm else "",
                "original_title": _html.unescape(om.group(1)) if om else "",
            }
        return out
    except Exception:
        return {}


def sync_input_aliases(inputs: list[dict]) -> dict:
    """把当前输入源的 Key、编号、API 名称、预设稳定名称记进本地台账。"""
    if not inputs:
        return {}
    st = _load_state()
    aliases = st.setdefault("input_aliases", {})
    if not isinstance(aliases, dict):
        aliases = {}
        st["input_aliases"] = aliases
    preset_titles = _preset_input_titles(_current_preset())
    for x in inputs:
        key = str(x.get("key") or "").strip()
        if not key:
            continue
        entry = aliases.setdefault(key, {})
        if not isinstance(entry, dict):
            entry = {}
            aliases[key] = entry
        titles = entry.setdefault("titles", [])
        nums = entry.setdefault("numbers", [])
        pt = preset_titles.get(key, {})
        for v in (x.get("title"), x.get("preset_title"), x.get("original_title"),
                  pt.get("preset_title"), pt.get("original_title")):
            s = str(v or "").strip()
            if s and s not in titles:
                titles.append(s)
        num = str(x.get("number") or "").strip()
        if num and num not in nums:
            nums.append(num)
        entry["number"] = num or entry.get("number", "")
        entry["type"] = str(x.get("type") or "") or entry.get("type", "")
        if pt.get("preset_title"):
            entry["preset_title"] = pt["preset_title"]
        if pt.get("original_title"):
            entry["original_title"] = pt["original_title"]
        entry["seen_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if len(titles) > 60:
            entry["titles"] = titles[-60:]
    _save_state(st)
    return aliases


# --------------------------------------------------------------------------
# 指纹与节点解析
# --------------------------------------------------------------------------
def _fp(trigger: str, function: str, target_key: str, delay: int = 0, duration: int = 0,
        value: str = "") -> str:
    """完整结构指纹：Value 参与其中，避免两条只有参数不同的条目被误判成重复/互相覆盖。"""
    return (f"{trigger}|{function}|{target_key or ZERO_KEY}|{int(delay or 0)}|{int(duration or 0)}"
            f"|{str(value or '').strip()}")


def _norm_duration(st: dict) -> int:
    return int(st.get("duration") or 0) or 500


def _fp_of_step(st: dict, tgt) -> str:
    """与 _trigger_node 保持一致：无参函数即使传入目标也不计入指纹。"""
    from core import function_contracts as fc
    ct = fc.contract(str(st.get("function") or "")) or {}
    key = str(tgt.get("key") or "") if (tgt and ct.get("needs_input", True)) else ""
    return _fp(str(st.get("trigger") or ""), str(st.get("function") or ""), key,
               int(st.get("delay_ms") or 0), _norm_duration(st), str(st.get("value") or ""))


def _unescape_attr(raw: str) -> str:
    return _html.unescape(raw).replace("&#xD;&#xA;", "\r\n").replace("&#xA;", "\n")


def _parse_nodes(raw_xml: str) -> list[dict]:
    """解析 Triggers 属性里的每个 InputTrigger，返回 [{fp, block, info}]。"""
    out = []
    for m in _NODE_RE.finditer(raw_xml):
        block = m.group(0)
        info = {"id": "", "trigger": "", "function": "", "target_key": "", "target_number": "",
                "delay": 0, "duration": 0, "value": ""}
        try:
            el = ET.fromstring(block)
            info["id"] = (el.findtext("ID") or "").strip()
            info["trigger"] = (el.findtext("Trigger") or "").strip()
            info["function"] = (el.findtext("Function") or "").strip()
            info["target_key"] = (el.findtext("Input/Key") or "").strip()
            info["target_number"] = (el.findtext("Input/Number") or "").strip()
            info["value"] = (el.findtext("Value") or "").strip()
            info["delay"] = int(float(el.findtext("Delay") or 0))
            info["duration"] = int(float(el.findtext("Duration") or 0))
        except Exception:
            for k, tag in (("id", "ID"), ("trigger", "Trigger"), ("function", "Function"),
                           ("target_key", "Input/Key"), ("target_number", "Input/Number"),
                           ("delay", "Delay"), ("duration", "Duration"), ("value", "Value")):
                mm = re.search(rf"<{re.escape(tag)}>(.*?)</{re.escape(tag)}>", block, re.S)
                if mm:
                    info[k] = mm.group(1).strip()
            try:
                info["delay"] = int(float(info["delay"] or 0))
                info["duration"] = int(float(info["duration"] or 0))
            except Exception:
                pass
        info["fp"] = _fp(info["trigger"], info["function"], info["target_key"],
                         info["delay"], info["duration"], info["value"])
        out.append({"fp": info["fp"], "block": block, "info": info})
    return out


def _render_nodes(open_tag: str, kept_blocks: list[str], new_nodes: list[str]) -> str:
    blocks = kept_blocks + new_nodes
    if not blocks:
        return open_tag.rstrip() + " />"
    return open_tag.rstrip() + ">\r\n" + "\r\n".join(blocks) + "\r\n</ArrayOfInputTrigger>"


def _managed_keys(entries) -> tuple[set, set]:
    """兼容新旧台账格式：新格式 [{id, fp}]，旧格式 [fp] 或 [id]。"""
    ids, fps = set(), set()
    for e in entries or []:
        if isinstance(e, dict):
            if e.get("id"):
                ids.add(str(e["id"]))
            if e.get("fp"):
                fps.add(str(e["fp"]))
        elif isinstance(e, str):
            fps.add(e)
    return ids, fps


def _attr_escape(s: str) -> str:
    """XML 属性值转义，与 vMix 预设里的写法一致（换行用 &#xD;&#xA;）。"""
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return s.replace("\r\n", "&#xD;&#xA;").replace("\n", "&#xD;&#xA;")


def _resolve(value, inputs: list[dict], aliases: dict | None = None, hint: dict | None = None):
    """按 Key / 编号 / 当前名 / 历史名解析输入源。

    列表视频（VideoList）换片时 API 的 title 会跟着当前片名变，但 Key 与编号不变。
    方案生成时记下 Key / 编号，部署时优先按它们对应；旧购物车没有 Key 时，
    再按本地名称历史台账与预设稳定标题反查，避免误报「输入不存在」。
    """
    s = str(value or "").strip()
    if aliases is None:
        aliases = _input_aliases_map(_load_state())
    by_key = {str(x.get("key", "")): x for x in inputs if x.get("key")}
    by_num = {str(x.get("number", "")): x for x in inputs}
    by_title = {str(x.get("title", "")): x for x in inputs if x.get("title")}

    # 1) 方案生成时记录的稳定标识
    hk = str((hint or {}).get("input_key") or "").strip()
    hn = str((hint or {}).get("input_number") or "").strip()
    if hk and hk in by_key:
        return by_key[hk]
    if hn and hn in by_num:
        return by_num[hn]
    if not s:
        return None

    # 2) 直接 Key / 编号 / 名称
    if s in by_key:
        return by_key[s]
    if s in by_num:
        return by_num[s]
    if s in by_title:
        return by_title[s]
    m = re.match(r"^(\d+)\s+(.+)$", s)  # 方案里形如「5 人名条.gtzip」
    if m and m.group(1) in by_num:
        return by_num[m.group(1)]
    m = re.match(r"^#?(\d+)$", s)
    if m and m.group(1) in by_num:
        return by_num[m.group(1)]

    # 3) 历史名称 / 预设稳定标题反查 Key
    prefix = s.split(" - ", 1)[0] if " - " in s else ""
    candidates: list[str] = []
    for k, e in aliases.items():
        if not isinstance(e, dict) or k not in by_key:
            continue
        titles = [str(t) for t in (e.get("titles") or []) if t]
        if s in titles or s == e.get("preset_title") or s == e.get("original_title"):
            candidates.append(k)
            continue
        # 动态片名共享同一个稳定前缀（如 'List.mp4 - Tunnel - 43781.mp4'）
        if prefix and any(" - " in t and t.split(" - ", 1)[0] == prefix for t in titles):
            candidates.append(k)
    if candidates:
        chosen = hk if hk in candidates else (next((k for k, x in by_key.items()
                                                    if str(x.get("number")) == hn and k in candidates), None)
                                              if hn else None)
        return by_key[chosen or candidates[0]]

    # 4) 用预设里的稳定 Title / OriginalTitle 识别动态片名
    for k, e in aliases.items():
        if not isinstance(e, dict) or k not in by_key:
            continue
        for stable in (e.get("preset_title"), e.get("original_title")):
            stable = str(stable or "").strip()
            if stable and (s == stable or s.startswith(stable + " - ")):
                return by_key[k]

    # 5) 前缀/后缀模糊匹配（保持原兼容行为）
    for x in inputs:
        t = str(x.get("title", ""))
        if t and (s == t or t.startswith(s) or s.endswith(t)):
            return x
    return None


def _input_aliases_map(st: dict) -> dict:
    a = st.get("input_aliases")
    return a if isinstance(a, dict) else {}


def _step_ref(st: dict, field: str, inputs: list[dict], aliases: dict):
    """解析步骤里的挂载输入或目标输入，附带生成时记录的 Key / 编号。"""
    return _resolve(st.get(field), inputs, aliases, {
        "input_key": st.get(field + "_key"),
        "input_number": st.get(field + "_number"),
    })


def _renamed_message(label: str, raw: str, hit: dict) -> str:
    """判断步骤里写的源名是否只是列表换片造成的旧名，返回提示语。"""
    raw = str(raw or "").strip()
    if not raw:
        return ""
    cur = str(hit.get("title") or "").strip()
    if raw == cur or raw == str(hit.get("key") or "") or raw == str(hit.get("number") or ""):
        return ""
    if raw.lstrip("#") == str(hit.get("number") or ""):
        return ""
    if re.match(r"^\d+\s+", raw) and cur and raw.endswith(cur):
        return ""
    return f"{label}名称已从「{raw}」变为「{cur}」，已按输入 #{hit.get('number', '')} / Key 自动对应"


def _trigger_node(st: dict, target, node_id: str | None = None) -> str:
    """按 vMix 26 预设里真实的 InputTrigger 结构生成一条节点。

    Value / 目标输入是否写入，一律由函数契约决定：
    - 官方参数含 Value 才写 <Value>；
    - 官方参数不含 Input 的目标一律写成空目标，避免「挂了目标输入但 vMix 忽略」的假配置。
    """
    from core import function_contracts as fc
    ct = fc.contract(str(st.get("function") or "")) or {}
    allow_input = ct.get("needs_input", True)
    key = target["key"] if (target and allow_input) else ZERO_KEY
    num = target["number"] if (target and allow_input) else "0"
    value = str(st.get("value") or "").strip() if ct.get("needs_value") else ""
    if value:
        value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    duration = _norm_duration(st)
    delay = int(st.get("delay_ms") or 0)
    f = [
        "  <InputTrigger>",
        "    <DisplayType>Default</DisplayType>",
        f"    <ID>{node_id or uuid.uuid4()}</ID>",
        "    <GetInputByNumber>false</GetInputByNumber>",
        "    <Disabled>false</Disabled>",
        "    <ControllerHidden>false</ControllerHidden>",
        f"    <Value>{value}</Value>" if value else "    <Value />",
        "    <SelectedIndex>0</SelectedIndex>",
        "    <ExpandedKey>None</ExpandedKey>",
        "    <Key>None</Key>",
        f"    <Function>{st['function']}</Function>",
        f"    <Duration>{duration}</Duration>",
        "    <Input>",
        f"      <Key>{key}</Key>",
        f"      <Number>{num}</Number>",
        "    </Input>",
        "    <Mix>0</Mix>",
        "    <ReplayChannel>Current</ReplayChannel>",
        "    <MIDIChannel>0</MIDIChannel>",
        "    <MIDINote>0</MIDINote>",
        "    <MIDIValue>0</MIDIValue>",
        "    <MIDIValueEnabled>false</MIDIValueEnabled>",
        "    <MIDIValueType>Default</MIDIValueType>",
        "    <JSIndex>0</JSIndex>",
        "    <JSButton>0</JSButton>",
        "    <JSPressureEnabled>false</JSPressureEnabled>",
        f"    <Delay>{delay}</Delay>",
        f"    <Trigger>{st['trigger']}</Trigger>",
        "  </InputTrigger>",
    ]
    return "\r\n".join(f)


# --------------------------------------------------------------------------
# 部署前验证（确定性规则引擎，非 AI）
# --------------------------------------------------------------------------
def _validate(steps: list[dict], inputs: list[dict], kept_by_key: dict[str, list[dict]],
              aliases: dict | None = None) -> dict:
    try:
        from core import trigger_catalog
        events = {e["name"] for e in trigger_catalog.EVENTS}
        fn_names = {f["name"] for f in trigger_catalog.functions()}
    except Exception:
        events, fn_names = set(), set()
    aliases = aliases if aliases is not None else _input_aliases_map(_load_state())

    issues: list[dict] = []
    seen: set[tuple] = set()

    def add(level: str, text: str) -> None:
        if not any(x["text"] == text for x in issues):
            issues.append({"level": level, "text": text})

    resolved = []
    for idx, st in enumerate(steps or [], 1):
        inp = _step_ref(st, "input", inputs, aliases)
        trig = str(st.get("trigger") or "").strip()
        fn = str(st.get("function") or "").strip()
        fi_raw = str(st.get("function_input") or "").strip()
        tgt = _step_ref(st, "function_input", inputs, aliases) if (fi_raw or st.get("function_input_key") or st.get("function_input_number")) else None
        delay = int(st.get("delay_ms") or 0)
        if not inp:
            add("block", f"第 {idx} 条：挂载输入「{st.get('input')}」在当前工程不存在")
            continue
        alias = (aliases or {}).get(str(inp.get("key") or ""), {})
        stable = {str(alias.get("preset_title") or ""), str(alias.get("original_title") or "")}
        msg = _renamed_message("挂载输入", st.get("input"), inp) if str(st.get("input") or "").strip() not in stable else ""
        if msg:
            add("warn", f"第 {idx} 条：{msg}")
        if trig not in events:
            add("block", f"第 {idx} 条：触发条件 {trig or '空'} 不在 vMix 26 的 6 种之内")
        if not fn:
            add("block", f"第 {idx} 条：缺少函数")
        elif fn_names and fn not in fn_names:
            add("block", f"第 {idx} 条：函数 {fn} 不在 vMix 官方函数清单里")
        # 契约校验：参数缺失/格式错误/无参函数误挂目标输入/转场按钮当切输入
        if fn:
            try:
                from core import function_contracts as fc
                for ci in fc.contract_issues(fn, str(st.get("value") or ""),
                                             str(tgt.get("key") or "") if tgt else "", trig):
                    add(ci["level"], f"第 {idx} 条：{ci['detail']}")
            except Exception:
                pass
        if fi_raw and not tgt:
            add("block", f"第 {idx} 条：目标输入「{fi_raw}」在当前工程不存在")
        elif tgt:
            talias = (aliases or {}).get(str(tgt.get("key") or ""), {})
            tstable = {str(talias.get("preset_title") or ""), str(talias.get("original_title") or "")}
            tmsg = _renamed_message("目标输入", fi_raw, tgt) if fi_raw not in tstable else ""
            if tmsg:
                add("warn", f"第 {idx} 条：{tmsg}")
        if delay > 30000:
            add("warn", f"第 {idx} 条：延迟超过 30 秒，将按 vMix 上限截为 30000 ms")
        if trig in ("OnTransitionIn", "OnTransitionOut") and (fn in _TRANSITION_FNS or fn in ("Cut", "Fade", "Zoom", "Merge")):
            add("warn", f"第 {idx} 条：转场效果 {fn} 挂在 {trig} 上无效（vMix 防循环规则会忽略）")
        itype = str(inp.get("type") or "")
        if trig == "OnCompletion" and itype and itype not in _COMPLETION_TYPES:
            add("warn", f"第 {idx} 条：OnCompletion 挂在 {itype} 类型输入上通常不会触发（仅视频/列表/照片/PPT 有效）")
        if trig == "OnCountdownCompleted" and itype and itype.lower() not in ("title", "colour"):
            add("warn", f"第 {idx} 条：OnCountdownCompleted 只对含倒计时的 Title 有效，当前输入类型为 {itype}")
        try:
            from core import function_contracts as fc
            ct_val = fc.contract(fn) or {}
            tkey = (str(tgt.get("key") or "") if tgt else "") if ct_val.get("needs_input", True) else ""
        except Exception:
            tkey = str(tgt.get("key") or "") if tgt else ""
        fp = _fp(trig, fn, tkey, min(delay, 30000), _norm_duration(st), str(st.get("value") or ""))
        sig = (str(inp.get("key") or ""), fp)
        if sig in seen:
            add("warn", f"第 {idx} 条：与本批前面某条完全重复，可能重复执行")
        seen.add(sig)
        for kept in kept_by_key.get(str(inp.get("key") or ""), []):
            ki = kept["info"]
            if ki["fp"] == fp:
                add("warn", f"第 {idx} 条：与「{inp.get('title', '')}」上已有的人工触发器完全重复，可能重复执行")
        if re.match(r"^OverlayInput(\d)(In|Out)$", fn) and trig in ("OnOverlayIn", "OnOverlayOut"):
            add("warn", f"第 {idx} 条：{fn} 挂在 {trig} 上可能形成叠加触发循环")
        resolved.append((inp, tgt, trig, fn, delay, fp))

    # 叠加通道 In/Out 延迟倒挂或相同
    ov: dict[str, dict[str, list[int]]] = {}
    for inp, tgt, trig, fn, delay, fp in resolved:
        m = re.match(r"^OverlayInput(\d)(In|Out)$", fn)
        if m:
            ov.setdefault(f"{inp.get('key')}|{m.group(1)}", {"In": [], "Out": []})[m.group(2)].append(delay)
    for chan, d in ov.items():
        if d["In"] and d["Out"] and set(d["In"]) & set(d["Out"]):
            add("warn", f"叠加通道 {chan.split('|')[1]} 的开启与关闭延迟相同，可能互相抵消")

    # 部署后单个输入条目数异常
    for key, group in kept_by_key.items():
        add_n = sum(1 for inp, *_ in resolved if str(inp.get("key") or "") == key)
        if len(group) + add_n > 25:
            title = next((x.get("title", "") for x in inputs if str(x.get("key", "")) == key), key)
            add("warn", f"「{title}」部署后将有 {len(group) + add_n} 条触发器，建议检查是否堆积")

    blocked = [x for x in issues if x["level"] == "block"]
    warns = [x for x in issues if x["level"] == "warn"]
    return {
        "level": "block" if blocked else ("warn" if warns else "pass"),
        "issues": issues,
        "block_count": len(blocked),
        "warn_count": len(warns),
        "summary": ("阻止部署：存在无效配置（输入 / 触发条件 / 函数 / 参数）" if blocked else
                    f"验证通过 · {len(warns)} 处提醒" if warns else "验证通过 · 无冲突"),
    }


# --------------------------------------------------------------------------
# 生成副本（默认按输入源整批覆盖；不依赖「人工/工具」区分）
# --------------------------------------------------------------------------
def build_copy(steps: list[dict], inputs: list[dict], validate: bool = True,
               mode: str = "by_input", scope_keys: list[str] | None = None,
               confirm_wipe: bool = False, preview: bool = False) -> dict:
    """mode: by_input=按选定源整批覆盖（默认，源由 scope_keys 或方案挂载源决定）；
    all=全工程清空覆盖；managed=旧模式（仅替换台账记录的条目）。
    preview=True 只做预演，不写文件、不改台账；删除非台账记录时须 confirm_wipe=True。
    """
    mode = str(mode or "by_input")
    if mode not in ("by_input", "all", "managed"):
        mode = "by_input"
    base = base_preset()
    if not base.get("ok"):
        return {"ok": False, "error": base.get("error", "找不到基准预设")}
    aliases = sync_input_aliases(inputs)
    src = Path(base["path"])
    text = src.read_text(encoding="utf-8")
    st = _load_state()
    managed = st.get("managed") or {}
    meta_by_key = {str(x.get("key") or ""): x for x in inputs if x.get("key")}

    # 解析基准所有 <Input> 的现有触发器
    parsed: dict[str, dict] = {}
    for m in _INPUT_TAG_RE.finditer(text):
        tag = m.group(0)
        km = re.search(r'\bKey="([^"]*)"', tag)
        key = km.group(1) if km else ""
        am = _TRIGGERS_ATTR_RE.search(tag)
        if not key or not am:
            continue
        raw_xml = _unescape_attr(am.group(0)[len('Triggers="'):-1])
        arr = _ARRAY_RE.search(raw_xml)
        if not arr:
            continue
        nodes = _parse_nodes(raw_xml)
        parsed[key] = {"open_tag": arr.group(1), "nodes": nodes}

    # 按稳定标识解析本批步骤并分组
    groups: dict[str, list[tuple[dict, object]]] = {}
    for stp in steps or []:
        inp = _step_ref(stp, "input", inputs, aliases)
        if not inp:
            continue
        tgt = _step_ref(stp, "function_input", inputs, aliases) if (stp.get("function_input") or stp.get("function_input_key") or stp.get("function_input_number")) else None
        groups.setdefault(str(inp.get("key", "")), []).append((stp, tgt))
    if not groups:
        return {"ok": False, "error": "没有可写入的触发器：请先生成方案，或检查方案里的输入名"}

    # 决定本次接管的输入源
    wanted = {str(k) for k in (scope_keys or []) if str(k)}
    if mode == "all":
        target_keys = set(parsed.keys()) | set(groups.keys())
    elif mode == "managed":
        target_keys = set(managed.keys()) | set(groups.keys())
    else:  # by_input
        target_keys = (wanted or set(groups.keys())) | set(groups.keys())

    # 逐源计算保留 / 删除清单
    deletions: list[dict] = []
    kept_by_key: dict[str, list[dict]] = {}
    for key, info in parsed.items():
        managed_ids, _managed_fps = _managed_keys(managed.get(key))
        # 只按节点 ID 标注来源：结构指纹相同不代表是同一条，避免误标「工具部署」
        is_managed = lambda n: bool(n["info"].get("id") and n["info"]["id"] in managed_ids)
        if mode in ("by_input", "all") and key in target_keys:
            kept, removed = [], info["nodes"]
        elif mode == "managed" and key in target_keys:
            kept = [n for n in info["nodes"] if not is_managed(n)]
            removed = [n for n in info["nodes"] if is_managed(n)]
        else:
            kept, removed = info["nodes"], []
        info["kept"], info["removed"] = kept, removed
        kept_by_key[key] = kept
        meta = meta_by_key.get(key, {})
        for n in removed:
            ni = n["info"]
            deletions.append({
                "key": key, "number": str(meta.get("number") or ""),
                "title": str(meta.get("title") or key),
                "id": ni.get("id") or "", "trigger": ni.get("trigger", ""),
                "function": ni.get("function", ""),
                "target_title": meta_by_key.get(ni.get("target_key"), {}).get("title", ""),
                "delay": ni.get("delay", 0), "duration": ni.get("duration", 0),
                "value": ni.get("value", ""),
                "origin": "tool" if ni.get("id") and ni["id"] in managed_ids else "other",
            })

    val = _validate(steps, inputs, kept_by_key, aliases) if validate else {"level": "pass", "issues": [], "summary": "已跳过验证", "block_count": 0, "warn_count": 0}
    if val["level"] == "block":
        return {"ok": False, "error": val["summary"], "validation": val}

    warnings: list[str] = [x["text"] for x in val["issues"] if x["level"] == "warn"]
    needs_confirm = any(d["origin"] == "other" for d in deletions)
    targets = [{"key": k, "number": str(meta_by_key.get(k, {}).get("number") or ""),
                "title": str(meta_by_key.get(k, {}).get("title") or k),
                "before": len(parsed.get(k, {}).get("nodes", [])),
                "after": len(groups.get(k, [])),
                "wiped": bool(k in target_keys and mode in ("by_input", "all"))}
               for k in sorted(target_keys, key=lambda x: (int(meta_by_key.get(x, {}).get("number") or 999), x))]

    if preview:
        return {"ok": True, "preview": True, "mode": mode, "targets": targets,
                "deletions": deletions, "needs_confirm": needs_confirm,
                "total_added": sum(len(v) for v in groups.values()),
                "validation": val, "warnings": warnings}
    if needs_confirm and not confirm_wipe:
        return {"ok": False, "needs_confirm": True, "mode": mode, "targets": targets,
                "deletions": deletions, "validation": val,
                "error": f"本次将覆盖 {sum(1 for d in deletions if d['origin'] == 'other')} 条未记入台账的触发器，请核对删除清单后确认"}

    # 逐段替换目标 <Input> 标签的 Triggers 属性，其它字节不动
    out, last, replaced, changes = [], 0, 0, []
    new_managed = dict(managed)
    total_kept = total_removed = 0
    for m in _INPUT_TAG_RE.finditer(text):
        tag = m.group(0)
        km = re.search(r'\bKey="([^"]*)"', tag)
        key = km.group(1) if km else ""
        am = _TRIGGERS_ATTR_RE.search(tag)
        info = parsed.get(key)
        spec = groups.get(key, [])
        if not key or (not info and not spec) or (key not in target_keys and not spec and not (info and info["removed"])):
            continue
        before = len(info["nodes"]) if info else 0
        kept = info["kept"] if info else []
        open_tag = info["open_tag"] if info else '<ArrayOfInputTrigger xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        new_specs = [(s, t, str(uuid.uuid4())) for s, t in spec]
        new_nodes = [_trigger_node(s, t, nid) for s, t, nid in new_specs]
        new_raw = _render_nodes(open_tag, [n["block"] for n in kept], new_nodes)
        if am:
            new_tag = _TRIGGERS_ATTR_RE.sub(lambda _: 'Triggers="' + _attr_escape(new_raw) + '"', tag, count=1)
        else:
            # 该输入原本没有 Triggers 属性：在标签末尾追加
            new_tag = tag.rstrip()
            if new_tag.endswith("/>"):
                new_tag = new_tag[:-2].rstrip() + ' Triggers="' + _attr_escape(new_raw) + '" />'
            else:
                new_tag = new_tag[:-1].rstrip() + ' Triggers="' + _attr_escape(new_raw) + '">'
        out.append(text[last:m.start()])
        out.append(new_tag)
        last = m.end()
        replaced += 1
        total_kept += len(kept)
        total_removed += len(info["removed"]) if info else 0
        if key in target_keys or new_nodes:
            if new_nodes:
                new_managed[key] = [{"id": nid, "fp": _fp_of_step(s, t)} for s, t, nid in new_specs]
            else:
                new_managed.pop(key, None)
        meta = meta_by_key.get(key, {})
        changes.append({
            "key": key,
            "number": str(meta.get("number", "")),
            "title": str(meta.get("title", "")),
            "before": before,
            "after": len(kept) + len(new_nodes),
            "kept_manual": len(kept),
            "removed_managed": len(info["removed"]) if info else 0,
            "added": [{
                "trigger": s.get("trigger", ""), "function": s.get("function", ""),
                "input": str(t.get("title", "")) if t else "",
                "delay": int(s.get("delay_ms") or 0),
                "value": str(s.get("value") or ""),
                "line": str(s.get("setup_line") or ""),
            } for s, t in spec],
        })
    if not replaced:
        return {"ok": False, "error": "没有匹配到任何输入标签，副本未生成", "validation": val}
    out.append(text[last:])
    content = "".join(out)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"{src.name}.{ts}.bak.vmix"
    shutil.copy2(src, backup)

    stem = Path(_current_preset()).stem or src.stem
    while True:
        mm = re.fullmatch(r"(.+)" + re.escape(COPY_TAG) + r"\d{8}_\d{6}", stem)
        if not mm:
            break
        stem = mm.group(1)
    copy = PRESET_DIR / f"{stem}{COPY_TAG}{ts}.vmix"
    copy.write_bytes(content.encode("utf-8"))

    mode_cn = {"by_input": "按源整批覆盖", "all": "全工程清空覆盖", "managed": "仅替换台账条目"}[mode]
    result = {
        "ok": True, "mode": mode, "mode_cn": mode_cn, "targets": targets, "deletions": deletions,
        "base": base["path"], "base_name": base["name"], "base_reason": base["reason"],
        "backup": str(backup), "copy": str(copy), "copy_name": copy.name,
        "changes": changes, "total_added": sum(len(v) for v in groups.values()),
        "kept_manual": total_kept, "removed_managed": total_removed,
        "validation": val, "warnings": warnings,
        "managed_count": sum(len(v) for v in new_managed.values() if isinstance(v, list)),
        "note": f"{mode_cn}：接管源上的全部旧触发器已清空，只写入本次清单；未接管的源原样不动。输入编号、Key、名称与 Stream Deck 按键不变。",
    }
    rec = dict(result)
    rec.update({"path": str(copy), "name": copy.name, "added": result["total_added"],
                "before_preset": _current_preset(),
                "managed_next": new_managed,
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    st["copies"] = (st["copies"] + [rec])[-20:]
    _save_state(st)
    return result


# --------------------------------------------------------------------------
# 载入（一键到底时前端直接带 confirm=True；护栏仍在后端）
# --------------------------------------------------------------------------
def _open_preset(path: Path) -> dict:
    url = f"{VMIX_API}?Function=OpenPreset&Value={urllib.parse.quote(str(path))}"
    try:
        with urllib.request.urlopen(url, timeout=12) as r:
            body = r.read().decode("utf-8", "replace")[:300]
            return {"dispatched": True, "http": r.status, "response": body}
    except Exception as e:
        return {"dispatched": True, "http": 0, "response": f"{type(e).__name__}: {str(e)[:200]}"}


def load_copy(path: str, confirm: bool, restore: bool = False) -> dict:
    if not confirm:
        return {"ok": False, "error": "需要确认才能载入"}
    p = Path(str(path or ""))
    live = _live_flags()
    if live["recording"] or live["streaming"]:
        return {"ok": False, "error": f"检测到正在{'录制/推流' if live['recording'] and live['streaming'] else ('录制' if live['recording'] else '推流')}，已拒绝载入。请先停止再试。"}
    st = _load_state()
    if restore:
        cur = _current_preset()
        allowed = {str(Path(cur).resolve()).lower()} if cur else set()
        allowed |= {str(Path(c["base"]).resolve()).lower() for c in st["copies"] if c.get("base")}
        allowed |= {str(Path(c["before_preset"]).resolve()).lower() for c in st["copies"] if c.get("before_preset")}
        if not p.is_file() or str(p.resolve()).lower() not in allowed:
            return {"ok": False, "error": "只能恢复当前打开的预设或副本的基准预设"}
    else:
        known = {str(Path(c["path"]).resolve()).lower() for c in st["copies"]}
        if not p.is_file() or str(p.resolve()).lower() not in known:
            return {"ok": False, "error": "这不是本工具生成的副本，拒绝载入"}
    r = _open_preset(p)
    for c in st["copies"]:
        if str(Path(c["path"]).resolve()).lower() == str(p.resolve()).lower():
            c["loaded_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if not restore and isinstance(c.get("managed_next"), dict):
                st["managed"] = c["managed_next"]
    if restore:
        st["managed"] = {}
    _save_state(st)
    return {"ok": True, "loaded": str(p), **r,
            "note": "已向 vMix 发出 OpenPreset。载入会重开整个工程并重置输入状态；请稍等几秒再切画面验证触发器。"}


# --------------------------------------------------------------------------
# 回读校准（载入后核对实际条数与预期）
# --------------------------------------------------------------------------
def verify_load() -> dict:
    st = _load_state()
    if not st["copies"]:
        return {"ok": False, "error": "还没有部署记录"}
    rec = st["copies"][-1]
    base = base_preset()
    if not base.get("ok"):
        return {"ok": False, "error": "读不到 vMix 当前预设"}
    path = Path(base["path"])
    text = path.read_text(encoding="utf-8")
    actual: dict[str, list[dict]] = {}
    for m in _INPUT_TAG_RE.finditer(text):
        tag = m.group(0)
        km = re.search(r'\bKey="([^"]*)"', tag)
        am = _TRIGGERS_ATTR_RE.search(tag)
        if km and am:
            actual[km.group(1)] = _parse_nodes(_unescape_attr(am.group(0)[len('Triggers="'):-1]))

    issues = []
    expected_total = 0
    for ch in rec.get("changes") or []:
        key = ch.get("key") or ""
        want = int(ch.get("after") or 0)
        expected_total += want
        got = len(actual.get(key, []))
        if key and got != want:
            issues.append(f"「{ch.get('title') or key}」实际 {got} 条，预期 {want} 条")
    actual_total = sum(len(v) for v in actual.values())
    # 台账里记录的节点 ID / 指纹是否都在当前预设里
    all_fps = {n["fp"] for nodes in actual.values() for n in nodes}
    # 兼容旧台账指纹（不含 Value 段）：新指纹去掉最后一段后与旧格式等价
    all_fps_legacy = {fp.rsplit("|", 1)[0] for fp in all_fps}
    all_ids = {n["info"].get("id") for nodes in actual.values() for n in nodes if n["info"].get("id")}
    missing = []
    for key, entries in (st.get("managed") or {}).items():
        for e in entries or []:
            if isinstance(e, dict):
                fp = e.get("fp")
                ok = (e.get("id") in all_ids) or (fp in all_fps or fp in all_fps_legacy)
            else:
                ok = (e in all_ids) or (e in all_fps or e in all_fps_legacy)
            if not ok:
                missing.append(e)
    if missing:
        issues.append(f"有 {len(missing)} 条预期触发器未在当前预设中找到，载入可能尚未完成或失败")
    return {
        "ok": not issues,
        "issues": issues,
        "checked_preset": path.name,
        "expected_total": expected_total,
        "actual_total": actual_total,
        "managed_count": sum(len(v) for v in (st.get("managed") or {}).values() if isinstance(v, list)),
        "verified_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# --------------------------------------------------------------------------
# 确定性校对：回读当前预设 + 冲突规则（不写入、不调用 AI）
# --------------------------------------------------------------------------
def _live_inputs() -> list[dict]:
    try:
        from core import trigger_catalog
        return trigger_catalog._api_inputs(ET.fromstring(_vmix_status_xml()))
    except Exception:
        return []


def _preset_input_meta(text: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for m in _INPUT_TAG_RE.finditer(text):
        tag = m.group(0)
        km = re.search(r'\bKey="([^"]*)"', tag)
        if not km:
            continue
        tm = re.search(r'\bTitle="([^"]*)"', tag)
        om = re.search(r'\bOriginalTitle="([^"]*)"', tag)
        out[km.group(1)] = {
            "title": _html.unescape(tm.group(1)) if tm else "",
            "original_title": _html.unescape(om.group(1)) if om else "",
        }
    return out


def _live_active_preview_keys(inputs: list[dict]) -> set[str]:
    """当前主画面 / 预监输入的 Key（可达性分析的起点）。"""
    try:
        xml = _vmix_status_xml()
        num2key = {str(x.get("number") or ""): str(x.get("key") or "") for x in inputs}
        out = set()
        for tag in ("active", "preview"):
            m = re.search(rf"<{tag}>(\d+)</{tag}>", xml, re.I)
            k = num2key.get(m.group(1), "") if m else ""
            if k:
                out.add(k)
        return out
    except Exception:
        return set()


def audit_conflicts(groups: dict[str, list[dict]], inputs: list[dict],
                    key_titles: dict[str, str] | None = None,
                    reachable_keys: set[str] | None = None) -> list[dict]:
    """确定性冲突检测 + 具体改法：函数契约违规、完全重复、同事件不同延迟、
    同事件 In/Out 抵消、触发链挂载点不可达、超上限等。"""
    meta = {str(x.get("key") or ""): x for x in inputs if x.get("key")}
    titles = key_titles or {}
    try:
        from core import trigger_catalog
        events = {e["name"] for e in trigger_catalog.EVENTS}
        fn_names = {f["name"] for f in trigger_catalog.functions()}
    except Exception:
        events, fn_names = set(), set()
    issues: list[dict] = []

    def label(n: dict) -> str:
        t = titles.get(n.get("target_key") or "", "") if n.get("target_key") not in ("", ZERO_KEY) else ""
        return f"{n['trigger']} - {n['function']}" + (f" - {t}" if t else "") + f" - {n['delay']}"

    def add(level: str, kind: str, text: str, key: str, ids: list[str],
            fixes: list[dict] | None = None, fix_text: str = "") -> None:
        if not any(x["text"] == text and x["key"] == key for x in issues):
            issues.append({"level": level, "kind": kind, "text": text, "key": key, "ids": ids,
                           "fixes": fixes or [], "fix_text": fix_text})

    def delfix(n: dict, reason: str) -> dict:
        return {"action": "delete", "id": n["id"], "reason": reason, "line": label(n)}

    for key, nodes in groups.items():
        if not nodes:
            continue
        info = meta.get(key, {})
        title = str(info.get("title") or key)
        itype = str(info.get("type") or "")
        by_sig: dict[tuple, list[dict]] = {}
        by_event_fn: dict[tuple, list[dict]] = {}
        ov: dict[str, dict[str, dict[str, list[dict]]]] = {}
        for n in nodes:
            sig = (n["trigger"], n["function"], n["target_key"] or ZERO_KEY, n["delay"], n["duration"])
            by_sig.setdefault(sig, []).append(n)
            by_event_fn.setdefault((n["trigger"], n["function"]), []).append(n)
            m = re.match(r"^OverlayInput(\d)(In|Out|Off)$", n["function"])
            if m:
                ev = ov.setdefault(m.group(1), {}).setdefault(n["trigger"], {"In": [], "Out": []})
                ev["In" if m.group(2) == "In" else "Out"].append(n)
            # 函数契约违规：Value 缺失/格式错、无参函数误挂目标输入、转场按钮被当成切输入
            try:
                from core import function_contracts as fc
                for ci in fc.contract_issues(n["function"], n.get("value", ""),
                                             n.get("target_key", ""), n.get("trigger", "")):
                    act, to = ci["fix_action"], ci["fix_to"]
                    fixes: list[dict] = []
                    ftext = ""
                    if act == "delete":
                        fixes = [delfix(n, ci["fix_reason"])]
                        ftext = f"删除 {n['id'][:8]}（{label(n)}）"
                    elif act == "set_value":
                        if to:
                            fixes = [{"action": "set_value", "id": n["id"], "to": to,
                                      "line": label(n), "reason": ci["fix_reason"]}]
                            ftext = f"把 {n['id'][:8]} 的 Value 设为 {to}（请按实际效果确认）"
                        else:
                            ftext = f"给 {n['id'][:8]} 补上符合格式的 Value"
                    elif act == "clear_target":
                        fixes = [{"action": "clear_target", "id": n["id"], "line": label(n),
                                  "reason": ci["fix_reason"]}]
                        ftext = f"去掉 {n['id'][:8]} 的多余目标输入"
                    elif act == "replace_function" and to:
                        fixes = [{"action": "replace_function", "id": n["id"], "to": to,
                                  "line": label(n), "reason": ci["fix_reason"]}]
                        ftext = f"把 {n['id'][:8]} 的函数改为 {to}"
                    add(ci["level"], "contract_" + ci["kind"], f"「{title}」{ci['detail']}",
                        key, [n["id"]], fixes, ftext)
            except Exception:
                pass
            if events and n["trigger"] not in events:
                add("block", "event", f"「{title}」的触发条件 {n['trigger'] or '空'} 不在 vMix 26 的 6 种之内",
                    key, [n["id"]], [delfix(n, "触发条件无效，vMix 不会执行")],
                    f"删除 {n['id'][:8]}（{label(n)}）")
            if fn_names and n["function"] not in fn_names:
                add("block", "function", f"「{title}」的函数 {n['function']} 不在官方函数清单里",
                    key, [n["id"]], [delfix(n, "函数无效，需确认正确函数名后再重配")],
                    f"删除 {n['id'][:8]} 后重新用官方函数配置")
            if n["delay"] > 30000:
                add("warn", "delay", f"「{title}」的 {n['function']} 延迟 {n['delay']}ms 超过 vMix 30 秒上限",
                    key, [n["id"]],
                    [{"action": "change_delay", "id": n["id"], "to": 30000, "line": label(n),
                      "reason": "vMix 单条延迟上限 30000ms"}],
                    f"把 {n['id'][:8]} 的延迟改为 30000ms")
            if n["trigger"] in ("OnTransitionIn", "OnTransitionOut") and n["function"] in _TRANSITION_FNS:
                add("warn", "loop", f"「{title}」在 {n['trigger']} 上用转场效果 {n['function']} 无效（vMix 防循环会忽略）",
                    key, [n["id"]], [delfix(n, "转场事件上执行转场会被防循环忽略")],
                    f"删除 {n['id'][:8]}（{label(n)}）")
            if n["trigger"] == "OnCompletion" and itype and itype not in _COMPLETION_TYPES:
                add("info", "type", f"「{title}」是 {itype} 类型，OnCompletion 可能不会触发", key, [n["id"]])
            if n["trigger"] == "OnCountdownCompleted" and itype and itype.lower() not in ("title", "colour"):
                add("info", "type", f"「{title}」是 {itype} 类型，OnCountdownCompleted 只对倒计时 Title 有效", key, [n["id"]])
            if re.match(r"^OverlayInput\d(In|Out)$", n["function"]) and n["trigger"] in ("OnOverlayIn", "OnOverlayOut"):
                add("warn", "loop", f"「{title}」的 {n['function']} 挂在 {n['trigger']} 上可能形成叠加触发循环",
                    key, [n["id"]], [delfix(n, "叠加事件里再开关叠加会形成循环，只保留转场事件上的那条")],
                    f"删除 {n['id'][:8]}（{label(n)}）")
        for sig, arr in by_sig.items():
            if len(arr) > 1:
                keep, drops = arr[0], arr[1:]
                fixes = [delfix(x, f"与保留项 {keep['id'][:8]} 完全相同，重复执行") for x in drops]
                add("warn", "duplicate",
                    f"「{title}」有 {len(arr)} 条完全相同的触发器：{sig[0]} → {sig[1]}（Delay {sig[3]}ms），会重复执行",
                    key, [x["id"] for x in arr], fixes,
                    f"保留 {keep['id'][:8]}，删除其余 {len(drops)} 条")
        for (trig, fn), arr in by_event_fn.items():
            if len(arr) > 1 and len({x["delay"] for x in arr}) > 1:
                ordered_arr = sorted(arr, key=lambda x: x["delay"])
                keep, drops = ordered_arr[0], ordered_arr[1:]
                ds = "、".join(str(x["delay"]) for x in arr)
                fixes = [delfix(x, f"同一事件重复触发 {fn}，与 {keep['id'][:8]}（{keep['delay']}ms）抢先/倒挂") for x in drops]
                add("warn", "race", f"「{title}」在 {trig} 上重复触发 {fn}（延迟 {ds}ms），不同延迟会互相抢先/倒挂",
                    key, [x["id"] for x in arr], fixes,
                    f"保留 {keep['id'][:8]}（Delay {keep['delay']}ms），删除其余 {len(drops)} 条；若确实想分两次执行可忽略")
        for ch, by_event in ov.items():
            for ev, d in by_event.items():
                if not (d["In"] and d["Out"]):
                    continue
                same = sorted({x["delay"] for x in d["In"]} & {x["delay"] for x in d["Out"]})
                for dl in same:
                    ins = [x for x in d["In"] if x["delay"] == dl]
                    outs = [x for x in d["Out"] if x["delay"] == dl]
                    involved = [x["id"] for x in ins + outs]
                    fixes = [delfix(x, f"同一事件 {ev} 下 {dl}ms 同时开/关叠加通道 {ch}，关闭会抵消开启") for x in outs]
                    add("warn", "cancel",
                        f"「{title}」在 {ev} 上对叠加通道 {ch} 同时有开启({len(ins)} 条)与关闭({len(outs)} 条)动作（{dl}ms），可能互相抵消",
                        key, involved, fixes,
                        f"保留开启项 {ins[0]['id'][:8]}，删除同事件同延迟的关闭项 {', '.join(x['id'][:8] for x in outs)}"
                        + "；若进入/退出分别在两个事件上则属正常配对，无需处理")
        if len(nodes) > 25:
            add("warn", "stack", f"「{title}」共有 {len(nodes)} 条触发器，建议检查是否堆积", key, [n["id"] for n in nodes])

    # 触发链可达性：挂在某源上的 OnTransitionIn/Out，若该源没有任何送进主画面/预监的路径，则永不触发
    if reachable_keys is not None:
        for key, nodes in groups.items():
            if not nodes or key in reachable_keys:
                continue
            susp = [n for n in nodes if n["trigger"] in ("OnTransitionIn", "OnTransitionOut")]
            if not susp:
                continue
            title = str((meta.get(key) or {}).get("title") or titles.get(key) or key)
            add("warn", "unreachable",
                f"「{title}」上挂了 {len(susp)} 条切入/切出触发器，但当前预设里没有把它送入主画面或预监的配置"
                "（也不是当前主画面/预监），这些触发条件可能永远不会执行",
                key, [n["id"] for n in susp], [],
                f"把这几条改挂到真正会切入的源上，或加一条 ActiveInput / CutDirect 把「{title}」送进主画面"
                "；若靠 Stream Deck / 外部快捷键切入可忽略此提醒")
    return issues


def audit(save: bool = False) -> dict:
    """确定性校对：点击校对/AI 复核时可选先保存当前工程，再回读预设列出触发器、冲突与具体改法。"""
    saved = save_current_preset() if save else {"ok": True, "saved": False, "skipped": True}
    base = base_preset()
    if not base.get("ok"):
        return {"ok": False, "error": base.get("error", "读不到当前预设"), "saved": saved}
    path = Path(base["path"])
    text = path.read_text(encoding="utf-8")
    st = _load_state()
    managed = st.get("managed") or {}
    inputs = _live_inputs()
    pmeta = _preset_input_meta(text)
    by_key = {str(x.get("key") or ""): x for x in inputs}
    key_titles = {k: (str(by_key.get(k, {}).get("title") or "") or pmeta.get(k, {}).get("title") or k) for k in pmeta}
    key_titles.update({str(x.get("key") or ""): str(x.get("title") or "") for x in inputs if x.get("key")})

    groups: dict[str, dict] = {}
    flat: dict[str, list[dict]] = {}
    for m in _INPUT_TAG_RE.finditer(text):
        tag = m.group(0)
        km = re.search(r'\bKey="([^"]*)"', tag)
        if not km:
            continue
        key = km.group(1)
        am = _TRIGGERS_ATTR_RE.search(tag)
        nodes = _parse_nodes(_unescape_attr(am.group(0)[len('Triggers="'):-1])) if am else []
        managed_ids, _ = _managed_keys(managed.get(key))
        live = by_key.get(key, {})
        entries = []
        for n in nodes:
            info = dict(n["info"])
            info["origin"] = "tool" if info.get("id") and info["id"] in managed_ids else "other"
            info["target_title"] = key_titles.get(info.get("target_key"), "") if info.get("target_key") else ""
            entries.append(info)
        flat[key] = entries
        groups[key] = {
            "key": key,
            "number": str(live.get("number") or ""),
            "title": str(live.get("title") or pmeta.get(key, {}).get("title") or key),
            "preset_title": pmeta.get(key, {}).get("title", ""),
            "original_title": pmeta.get(key, {}).get("original_title", ""),
            "type": str(live.get("type") or ""),
            "triggers": entries,
        }
    from core import function_contracts as fc
    reachable = _live_active_preview_keys(inputs)
    for arr in flat.values():
        for n in arr:
            if fc.is_program_entry(n["function"]) and n.get("target_key"):
                reachable.add(n["target_key"])
    issues = audit_conflicts(flat, inputs, key_titles, reachable)
    total = sum(len(v) for v in flat.values())
    tool_count = sum(1 for arr in flat.values() for n in arr if n["origin"] == "tool")
    ordered = sorted(groups.values(), key=lambda g: (int(g["number"]) if g["number"].isdigit() else 999, g["title"]))

    all_fixes = [f for x in issues for f in (x.get("fixes") or [])]
    # 同一条若已建议「换函数」，就不再同时建议「清目标输入」（两者互斥，换函数会保留/重建目标）
    replace_ids = {f["id"] for f in all_fixes if f.get("action") == "replace_function"}
    all_fixes = [f for f in all_fixes if not (f.get("action") == "clear_target" and f["id"] in replace_ids)]
    delete_ids = {f["id"] for f in all_fixes if f.get("action") == "delete"}
    all_fixes = [f for f in all_fixes if not (f.get("action") == "change_delay" and f["id"] in delete_ids)]
    delay_changes = {f["id"]: int(f["to"]) for f in all_fixes
                     if f.get("action") == "change_delay" and str(f.get("to", "")).isdigit()}
    value_changes = {f["id"]: str(f.get("to") or "") for f in all_fixes if f.get("action") == "set_value"}
    clear_targets = {f["id"] for f in all_fixes if f.get("action") == "clear_target"}
    replacements = {f["id"]: str(f.get("to")) for f in all_fixes
                    if f.get("action") == "replace_function" and f.get("to")}
    affected = {x["key"] for x in issues if x.get("fixes") and x.get("key")}
    fixed_steps: list[dict] = []
    for g in ordered:
        if g["key"] not in affected:
            continue
        for n in flat.get(g["key"], []):
            if n["id"] in delete_ids:
                continue
            d = dict(n)
            if n["id"] in delay_changes:
                d["delay"] = delay_changes[n["id"]]
            if n["id"] in value_changes:
                d["value"] = value_changes[n["id"]]
            if n["id"] in clear_targets:
                d["target_key"] = d["target_number"] = ""
            if n["id"] in replacements:
                newfn = replacements[n["id"]]
                d["function"] = newfn
                ct = fc.contract(newfn) or {}
                if not ct.get("needs_input", True):
                    d["target_key"] = d["target_number"] = ""
                if not ct.get("needs_value"):
                    d["value"] = ""
            tgt_key = d.get("target_key") or ""
            tgt_title = key_titles.get(tgt_key, "") if tgt_key and tgt_key != ZERO_KEY else ""
            tgt_num = d.get("target_number") or ""
            line = (f"{d['trigger']} - {d['function']}"
                    + (f" - {tgt_num} {tgt_title}".rstrip() if tgt_title else "")
                    + f" - {d['delay']}")
            if str(d.get("value") or "").strip():
                line += f" · 值 {d['value']}"
            fixed_steps.append({
                "input": g["title"], "input_key": g["key"], "input_number": g["number"],
                "trigger": d["trigger"], "function": d["function"],
                "function_input": tgt_title, "function_input_key": tgt_key if tgt_key != ZERO_KEY else "",
                "function_input_number": tgt_num,
                "value": str(d.get("value") or ""),
                "delay_ms": d["delay"], "duration": d["duration"], "setup_line": line,
            })
    counts = {}
    for f in all_fixes:
        counts[f.get("action")] = counts.get(f.get("action"), 0) + 1
    labels = {"delete": "删除", "change_delay": "修改延迟", "set_value": "补/改 Value",
              "clear_target": "清多余目标输入", "replace_function": "更换函数"}
    parts = [f"{labels[a]} {counts[a]} 条" for a in labels if counts.get(a)]
    fix_summary = "无需修改" if not all_fixes else "建议 " + "、".join(parts) + f"，涉及 {len(affected)} 个源"
    saved_note = ("" if not save else
                  (" · 已先保存当前工程" if saved.get("ok") else f" · 保存失败：{saved.get('reason', '')}"))
    return {
        "ok": True,
        "preset": base["path"],
        "preset_name": base["name"],
        "read_from": base["reason"],
        "saved": saved,
        "total": total,
        "tool_count": tool_count,
        "other_count": total - tool_count,
        "groups": ordered,
        "issues": issues,
        "fixes": all_fixes,
        "fix_summary": fix_summary,
        "fixed_steps": fixed_steps,
        "block_count": sum(1 for x in issues if x["level"] == "block"),
        "warn_count": sum(1 for x in issues if x["level"] == "warn"),
        "summary": (f"回读 {base['name']} · 共 {total} 条（上次工具部署 {tool_count} / 其他 {total - tool_count}）"
                    + (f" · {len(issues)} 处冲突/提醒" if issues else " · 无冲突")
                    + f" · {fix_summary}" + saved_note),
        "audited_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def audit_ai(context: str = "") -> dict:
    """可选 AI 只读复核：先保存当前工程并确定性校对，再用 AI 解释原因、给具体改法建议，不执行任何写入。"""
    a = audit(save=True)
    if not a.get("ok"):
        return {"ok": False, "error": a.get("error", "读不到当前预设"), "saved": a.get("saved")}
    from core import llm_client, function_contracts as fc
    compact = [{
        "key": g["key"], "number": g["number"], "title": g["title"],
        "triggers": [{"id": t["id"], "trigger": t["trigger"], "function": t["function"],
                      "target": t.get("target_title") or "", "value": t.get("value", ""),
                      "params": (fc.contract(t["function"]) or {}).get("params", ""),
                      "semantics": (fc.contract(t["function"]) or {}).get("semantics", ""),
                      "delay": t["delay"], "duration": t.get("duration", 0), "origin": t["origin"]}
                     for t in g["triggers"]],
    } for g in a["groups"] if g["triggers"]]
    valid_ids = {t["id"] for g in compact for t in g["triggers"]}
    node_by_id = {t["id"]: t for g in compact for t in g["triggers"]}
    knowledge = fc.prompt_knowledge()
    sys = f"""你是 vMix 26 触发器配置的只读复核助手。下面是从当前 .vmix 预设中确定性读出的触发器清单（含每条的官方参数要求、Value 实际值、函数语义），以及规则引擎检出的冲突与建议改法。
你的任务：用简短中文解释可能的现象原因，并给出具体、可执行的修改建议。你只能提建议，不能也不应假设自己会修改任何文件。
{knowledge}
【复核要点】
- 先按「官方参数要求」核对每条的 value：参数含 Value 但 value 为空或格式不对，该条不会生效，必须指出并给出具体值。
- 参数 None 的函数挂了目标输入、或把转场按钮当切输入用，都属配置错误。
- 触发条件挂在一个没有进入主画面路径的源上，会永不触发。
只输出一个 JSON 对象，不要 markdown、不要额外文字：
{{"summary":"一句中文总评","points":["要点1","要点2"],"suggestions":[{{"id":"节点ID","action":"delete|change_delay|set_value|replace_function|clear_target|keep","to":300,"reason":"简短中文"}}]}}
要求：
- suggestions 里的 id 必须逐字来自清单中的 ID；不要编造清单里不存在的触发器；同一 ID 不要重复。
- change_delay 的 to 必须是 0 到 30000 的整数毫秒；set_value 的 to 必须是符合该函数 Value 格式的字符串；replace_function 的 to 必须是官方函数名；clear_target 与 delete/keep 不需要 to。
- 拿不准就给 keep 并说明理由；如果没有需要改的，明确写「无需修改」，不要为了让建议非空而乱删。"""
    user = json.dumps({"issues": a["issues"], "fixes": a.get("fixes") or [],
                       "groups": compact, "user_context": str(context or "")[:800]},
                      ensure_ascii=False)
    try:
        reply = llm_client._chat([{"role": "system", "content": sys}, {"role": "user", "content": user}])
        s = (reply or "").strip()
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I).strip()
        i, j = s.find("{"), s.rfind("}")
        data = json.loads(s[i:j + 1] if i >= 0 and j > i else s)
        clean, seen = [], set()
        for x in (data.get("suggestions") or []):
            if not isinstance(x, dict) or x.get("id") not in valid_ids or x.get("id") in seen:
                continue
            act = x.get("action")
            if act not in ("delete", "change_delay", "set_value", "replace_function", "clear_target", "keep"):
                continue
            to = None
            node = node_by_id.get(x["id"], {})
            ct = fc.contract(node.get("function", "")) or {}
            if act == "change_delay":
                try:
                    to = int(x.get("to"))
                except (TypeError, ValueError):
                    continue
                if not (0 <= to <= 30000):
                    continue
            elif act == "set_value":
                to = str(x.get("to") or "").strip()
                ok, _ = fc.validate_value(ct.get("fmt"), to)
                if not ok:
                    continue
            elif act == "replace_function":
                to = str(x.get("to") or "").strip()
                if to not in fc.contracts():
                    continue
            seen.add(x["id"])
            clean.append({"id": x["id"], "action": act, "to": to,
                          "reason": str(x.get("reason") or "")[:200]})
        changes = [x for x in clean if x["action"] != "keep"]
        return {
            "ok": True,
            "summary": str(data.get("summary") or "")[:300],
            "points": [str(x)[:300] for x in (data.get("points") or []) if str(x).strip()][:8],
            "suggestions": clean[:20],
            "no_change_needed": not changes,
            "model": llm_client.load_config().get("model", ""),
            "saved": a.get("saved"),
            "audit_summary": a["summary"],
            "fix_summary": a["fix_summary"],
        }
    except Exception as e:
        return {"ok": False, "error": f"AI 复核失败：{str(e)[:200]}",
                "saved": a.get("saved"), "audit_summary": a["summary"]}
