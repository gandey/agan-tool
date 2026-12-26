"""vMix 快捷函数契约（单一事实来源）。

解决问题：过去只有「488 个函数名白名单」，没有「每个函数要什么参数、参数什么格式、
函数到底做什么」。于是 AI 靠名字猜语义、写入层把 <Value /> 永远留空、校对层看不到
参数缺失、AI 复核也拿不到参数信息 —— 任何带 Value 的函数、任何无参函数都会重复踩坑。

本模块从 config/trigger_functions.json 的 params/desc 自动推导全部 488 个函数的契约，
再用 OVERRIDES 补充高频/易错函数的语义、常见误用与替代函数，向所有层提供：

- contract(name)              : 单个函数的完整契约
- contracts()                 : 全部契约
- validate_value(fmt, value)  : Value 格式校验
- contract_issues(...)        : 一条触发器的契约违规清单（生成/部署/校对/AI 共用）
- prompt_knowledge()          : 注入大模型提示词的参数格式与语义知识
- fn_lines_with_contract()    : 带参数标记的函数名清单（替换纯名字清单）
- is_program_entry(fn)        : 该函数能否把一个输入送进主画面/预监（可达性分析用）

各层不得再自行硬编码函数参数规则，一律调用本模块。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FUNC_PATH = BASE / "config" / "trigger_functions.json"

ZERO_KEY = "00000000-0000-0000-0000-000000000000"

# --------------------------------------------------------------------------
# Value 格式规范：fmt -> (说明, 示例, 正则, 额外校验)
# --------------------------------------------------------------------------
# fmt -> 可直接填入 Value 的示例值（用于生成「按建议生成方案」）
VALUE_SAMPLES = {
    "volume_ms": "100,5000", "volume": "80", "duration_ms": "1000", "number": "255",
    "bus": "M", "transition": "Fade", "text": "", "channel_volume": "1,80", "generic": "",
}

VALUE_FORMATS = {
    "volume_ms": ("目标音量 0-100,渐变毫秒数", "100,5000（5 秒淡入到 100）/ 0,3000（3 秒淡出到 0）",
                  r"^(\d{1,3})\s*,\s*(\d+)$"),
    "volume": ("音量 0-100", "80", r"^\d{1,3}$"),
    "duration_ms": ("时长，毫秒", "1000", r"^\d+$"),
    "number": ("整数数值", "255", r"^\d+$"),
    "bus": ("音频总线 M/A/B/C/D/E/F/G", "A", r"^[MABCDEFG]$"),
    "transition": ("转场效果名称", "Fade", None),
    "text": ("文本值", "Fade", None),
    "channel_volume": ("声道号,音量 0-100", "1,80", r"^\d+\s*,\s*\d{1,3}$"),
    "generic": ("函数要求的数值（见官方说明）", "", None),
}

# --------------------------------------------------------------------------
# 人工覆盖：高频 / 易错函数的语义、误用、替代
# 只写「自动推导无法得出」的知识，其余一律由 params/desc 推导
# --------------------------------------------------------------------------
OVERRIDES = {
    "Transition1": dict(effect="transition_button", semantics="点击主窗口转场按钮 1，把当前预监画面按该按钮的转场送上主画面；不接受目标输入",
                        mistake="常被误当成『切到指定输入』而挂上目标输入，实际会把预监画面切出去", replacement=["ActiveInput", "CutDirect", "PreviewInput"]),
    "Transition2": dict(effect="transition_button", semantics="点击主窗口转场按钮 2，只对当前预监生效；不接受目标输入",
                        mistake="挂目标输入无效", replacement=["ActiveInput", "CutDirect"]),
    "Transition3": dict(effect="transition_button", semantics="点击主窗口转场按钮 3，只对当前预监生效；不接受目标输入",
                        mistake="挂目标输入无效", replacement=["ActiveInput", "CutDirect"]),
    "Transition4": dict(effect="transition_button", semantics="点击主窗口转场按钮 4，只对当前预监生效；不接受目标输入",
                        mistake="挂目标输入无效", replacement=["ActiveInput", "CutDirect"]),
    "ActiveInput": dict(effect="switch_program", semantics="把指定输入直接送到主输出（Program），是最可靠的『切到某个源』函数",
                        mistake="不要用 Transition1 代替它"),
    "CutDirect": dict(effect="switch_program", semantics="把指定输入直接硬切到主输出，且不改变预监",
                      mistake="不要用 Transition1 代替它"),
    "PreviewInput": dict(effect="switch_preview", semantics="把指定输入送到预监（Preview），还需转场按钮才会进主画面"),
    "Stinger1": dict(effect="switch_program", semantics="用 Stinger 1 转场把指定输入送上主画面"),
    "Stinger2": dict(effect="switch_program", semantics="用 Stinger 2 转场把指定输入送上主画面"),
    "Stinger3": dict(effect="switch_program", semantics="用 Stinger 3 转场把指定输入送上主画面"),
    "Stinger4": dict(effect="switch_program", semantics="用 Stinger 4 转场把指定输入送上主画面"),
    "SetVolumeFade": dict(fmt="volume_ms", semantics="在指定毫秒内把某个输入的音量渐变到目标音量",
                          mistake="渐变毫秒数必须写在 Value（如 100,5000），不是 Duration；Duration 是转场时长，写了也会被忽略"),
    "SetVolume": dict(fmt="volume", semantics="立即把某个输入的音量设为 0-100"),
    "SetMasterVolume": dict(fmt="volume", semantics="立即把主输出音量设为 0-100"),
    "SetFader": dict(fmt="number", semantics="设置 T-Bar 推子 0-255，255 表示切到预监"),
    "OverlayInput1Off": dict(effect="overlay", semantics="立即关闭叠加通道 1，官方参数 None，不需要目标输入",
                             mistake="官方参数 None，挂目标输入会被忽略；不要靠它做淡出"),
    "OverlayInput2Off": dict(effect="overlay", semantics="立即关闭叠加通道 2，官方参数 None"),
    "OverlayInput3Off": dict(effect="overlay", semantics="立即关闭叠加通道 3，官方参数 None"),
    "OverlayInput4Off": dict(effect="overlay", semantics="立即关闭叠加通道 4，官方参数 None"),
    "AudioOn": dict(semantics="打开指定输入的音频"),
    "AudioOff": dict(semantics="关闭指定输入的音频"),
    "Play": dict(semantics="播放/继续播放指定输入"),
    "Pause": dict(semantics="暂停指定输入"),
}

# 转场按钮 / 推子类：点了不指定输入，只作用于当前预监
_TRANSITION_BUTTONS = {"Transition1", "Transition2", "Transition3", "Transition4", "SetFader", "FadeToBlack"}
# 能把某个输入送进 Program 或 Preview 的函数（用于挂载点可达性分析）
_PROGRAM_ENTRY_EXACT = {
    "ActiveInput", "CutDirect", "PreviewInput", "Stinger1", "Stinger2", "Stinger3", "Stinger4",
    "QuickPlay", "SetFader",
}
_PROGRAM_ENTRY_RE = re.compile(r"^(PreviewInput|ActiveInput|CutDirect|Stinger\d|SetDynamicInput\d|SetOutput\d|SetOutput\w*)$")


def _functions() -> list[dict]:
    try:
        return json.loads(FUNC_PATH.read_text(encoding="utf-8")).get("functions", [])
    except Exception:
        return []


def _derive_fmt(name: str, desc: str, desc_cn: str) -> str:
    """从官方说明里的 Value = ... 推导数值格式。"""
    s = f"{desc} {desc_cn}"
    if "0-100,milliseconds" in s.lower() or "0-100,毫秒" in s.lower() or "0-100,millisec" in s.lower():
        return "volume_ms"
    if "channel,volume" in s.lower() or "声道,音量" in s:
        return "channel_volume"
    if "0-255" in s:
        return "number"
    if "duration ms" in s.lower() or "持续时间 毫秒" in s or "duration milliseconds" in s.lower():
        return "duration_ms"
    if "value = transition" in s.lower() or "数值 = 转场" in s:
        return "transition"
    if "volume 0-100" in s.lower() or "音量 0-100" in s:
        return "volume"
    if "m,a,b,c,d,e,f,g" in s.lower():
        return "bus"
    if "value = key" in s.lower() or "value = keys" in s.lower() or "数值 = 名称" in s or "数值 = 密钥" in s:
        return "text"
    if "value = value" in s.lower() or "数值 = 值" in s or "数值 = 输入" in s:
        return "text"
    return "generic"


def _derive_effect(name: str, cat: str, needs_input: bool) -> str:
    if name in _TRANSITION_BUTTONS:
        return "transition_button"
    if name in ("ActiveInput", "CutDirect"):
        return "switch_program"
    if name == "PreviewInput":
        return "switch_preview"
    if name.startswith("Stinger"):
        return "switch_program"
    if cat == "Overlay" or re.match(r"^OverlayInput\d", name):
        return "overlay"
    if cat == "Audio" or name.startswith(("Audio", "SetVolume", "SetGain", "Bus", "Master", "Solo")):
        return "audio"
    if cat == "Transition":
        return "transition"
    if cat == "Input":
        return "input_control"
    return "general"


def _to_contract(f: dict) -> dict:
    name = str(f.get("name") or "")
    cat = str(f.get("cat") or "General")
    params = str(f.get("params") or "None")
    parts = {p.strip() for p in params.split(",") if p.strip()}
    desc = str(f.get("desc") or "")
    desc_cn = str(f.get("desc_cn") or "")
    ov = OVERRIDES.get(name, {})
    c = {
        "name": name,
        "cat": cat,
        "params": params,
        "needs_input": "Input" in parts,
        "needs_value": "Value" in parts,
        "needs_channel": "Channel" in parts,
        "needs_duration": "Duration" in parts,
        "fmt": ov.get("fmt") or (_derive_fmt(name, desc, desc_cn) if "Value" in parts else None),
        "effect": ov.get("effect") or _derive_effect(name, cat, "Input" in parts),
        "semantics": ov.get("semantics") or desc_cn or desc or "",
        "mistake": ov.get("mistake") or "",
        "replacement": list(ov.get("replacement") or []),
        "value_hint": (VALUE_FORMATS.get(ov.get("fmt") or _derive_fmt(name, desc, desc_cn), VALUE_FORMATS["generic"])[0]
                       if "Value" in parts else ""),
        "value_example": (VALUE_FORMATS.get(ov.get("fmt") or _derive_fmt(name, desc, desc_cn), VALUE_FORMATS["generic"])[1]
                          if "Value" in parts else ""),
        "desc": desc,
        "desc_cn": desc_cn,
    }
    return c


_CACHE: dict | None = None


def contracts() -> dict[str, dict]:
    global _CACHE
    if _CACHE is None:
        _CACHE = {c["name"]: c for c in (_to_contract(f) for f in _functions())}
    return _CACHE


def contract(name: str) -> dict | None:
    return contracts().get(str(name or "").strip())


def is_program_entry(fn: str) -> bool:
    """该函数能否把某个输入送进主画面/预监（可达性分析用）。"""
    c = contract(fn)
    if c and c["effect"] in ("switch_program", "switch_preview"):
        return True
    return fn in _PROGRAM_ENTRY_EXACT or bool(_PROGRAM_ENTRY_RE.match(fn or ""))


def is_transition_button(fn: str) -> bool:
    c = contract(fn)
    return bool(c and c["effect"] == "transition_button")


# --------------------------------------------------------------------------
# Value 校验
# --------------------------------------------------------------------------
def validate_value(fmt: str | None, value: str) -> tuple[bool, str]:
    """返回 (是否合法, 错误说明)。fmt=None 表示该函数不接受 Value。"""
    spec = VALUE_FORMATS.get(fmt or "generic", VALUE_FORMATS["generic"])
    v = str(value or "").strip()
    if not v:
        return False, "Value 为空"
    regex = spec[2]
    if regex and not re.match(regex, v):
        return False, f"格式应为「{spec[0]}」，示例 {spec[1] or '见官方说明'}"
    if fmt == "volume_ms":
        m = re.match(regex, v)
        vol, ms = int(m.group(1)), int(m.group(2))
        if vol > 100:
            return False, "音量必须在 0-100"
        if ms <= 0:
            return False, "毫秒数必须大于 0"
    elif fmt == "volume":
        if int(v) > 100:
            return False, "音量必须在 0-100"
    elif fmt == "duration_ms" and int(v) <= 0:
        return False, "时长必须大于 0"
    elif fmt == "channel_volume":
        m = re.match(regex, v)
        if int(m.group(2)) > 100:
            return False, "音量必须在 0-100"
    return True, ""


def value_label(fmt: str | None) -> str:
    return VALUE_FORMATS.get(fmt or "generic", VALUE_FORMATS["generic"])[0]


def value_example(fmt: str | None) -> str:
    return VALUE_FORMATS.get(fmt or "generic", VALUE_FORMATS["generic"])[1]


# --------------------------------------------------------------------------
# 契约校验：生成层、部署验证层、确定性校对层、AI 复核层共用
# --------------------------------------------------------------------------
def contract_issues(fn: str, value: str = "", target_key: str = "",
                    trigger: str = "") -> list[dict]:
    """返回一条触发器的契约违规清单。

    每项：{kind, level, detail, fix_action, fix_to, fix_reason}
    level: block=会导致该条完全不生效；warn=配置多余/有风险；info=提示
    """
    c = contract(fn)
    if not c:
        return [{"kind": "unknown_function", "level": "block", "detail": f"函数 {fn} 不在官方函数清单里",
                 "fix_action": "delete", "fix_to": "", "fix_reason": "函数无效，vMix 不会执行"}]
    out: list[dict] = []
    v = str(value or "").strip()
    has_target = bool(str(target_key or "").strip()) and str(target_key) != ZERO_KEY

    if c["needs_value"]:
        ok, msg = validate_value(c["fmt"], v)
        if not ok:
            ex = value_example(c["fmt"])
            sample = VALUE_SAMPLES.get(c["fmt"], "")
            # 淡出场景给淡出示例，避免把「淡入到 100」建议到切出事件上
            if c["fmt"] == "volume_ms" and trigger in ("OnTransitionOut", "OnOverlayOut"):
                sample = "0,3000"
            out.append({
                "kind": "missing_value" if not v else "bad_value",
                "level": "block",
                "detail": (f"{fn} 需要 Value（{value_label(c['fmt'])}）"
                           + (f"，示例 {ex}" if ex else "") + (f"，当前为空" if not v else f"，当前值「{v}」不合法：{msg}")),
                "fix_action": "set_value", "fix_to": sample,
                "fix_reason": f"{fn} 的参数必须写在 Value 里" + (f"（建议 {sample}，请按实际效果确认）" if sample else "（需人工给出具体值）"),
            })
    elif v:
        out.append({"kind": "unexpected_value", "level": "warn",
                    "detail": f"{fn} 官方参数不含 Value，当前值「{v}」会被忽略",
                    "fix_action": "set_value", "fix_to": "", "fix_reason": "该函数不接受 Value"})

    if c["needs_input"] and not has_target:
        out.append({"kind": "missing_input", "level": "block",
                    "detail": f"{fn} 需要目标输入（官方参数 {c['params']}），当前为空",
                    "fix_action": "delete", "fix_to": "", "fix_reason": "缺少目标输入，vMix 不会执行"})
    elif not c["needs_input"] and has_target:
        rep = "、".join(c["replacement"][:3])
        detail = f"{fn} 官方参数 {c['params']} 不含目标输入，挂的目标输入会被忽略"
        if c["effect"] == "transition_button":
            detail += f"；它只对当前预监生效，不会切到指定输入"
        if rep:
            detail += f"；若要切到指定输入请改用 {rep}"
        out.append({"kind": "unexpected_input", "level": "warn",
                    "detail": detail, "fix_action": "clear_target", "fix_to": "",
                    "fix_reason": c["mistake"] or "该函数不接受目标输入"})

    if c["effect"] == "transition_button" and has_target:
        rep = c["replacement"][0] if c["replacement"] else ""
        out.append({"kind": "not_a_switch", "level": "warn",
                    "detail": f"「{trigger or '该事件'} → {fn}」只是点击转场按钮，不会把目标输入送进主画面"
                              + (f"；想切到指定输入应改用 {rep}" if rep else ""),
                    "fix_action": "replace_function", "fix_to": rep,
                    "fix_reason": "函数语义不匹配：转场按钮不接受目标输入"})
    return out


# --------------------------------------------------------------------------
# 给大模型提示词用的知识（替代纯函数名清单）
# --------------------------------------------------------------------------
def fn_lines_with_contract() -> str:
    """按分类列出函数名 + 参数标记，让模型选函数时就知道参数要求。"""
    by_cat: dict[str, list[str]] = {}
    for name, c in sorted(contracts().items()):
        mark = ""
        if c["needs_value"]:
            mark += f"[值:{value_label(c['fmt'])}]"
        if c["needs_input"]:
            mark += "[输入]"
        if not c["needs_value"] and not c["needs_input"]:
            mark = "[无参]"
        by_cat.setdefault(c["cat"], []).append(f"{name}{mark}")
    return "\n".join(f"{cat}: {', '.join(names)}" for cat, names in sorted(by_cat.items()))


def prompt_knowledge() -> str:
    """参数格式规范 + 语义/误用对照，注入方案生成与 AI 复核的提示词。"""
    lines = ["【Value 参数格式规范】函数带 [值:...] 标记时，必须在步骤里给出 value 字段，格式如下："]
    for fmt, (hint, ex, _) in VALUE_FORMATS.items():
        if fmt == "generic":
            continue
        lines.append(f"  - {fmt}：{hint}；示例 {ex}")
    lines.append("  - 关键：SetVolumeFade 的渐变毫秒数写在 value（如 100,5000 淡入 / 0,3000 淡出），"
                 "绝不能写进 duration；duration 只用于转场效果本身。")
    lines.append("")
    lines.append("【函数语义与常见误用】选函数前必须核对：")
    for name, c in sorted(contracts().items()):
        if not (c["mistake"] or c["effect"] in ("transition_button", "switch_program", "switch_preview")):
            continue
        seg = f"  - {name}（{c['params']}）：{c['semantics']}"
        if c["mistake"]:
            seg += f"；易错：{c['mistake']}"
        if c["replacement"]:
            seg += f"；需要切到指定输入时用 {', '.join(c['replacement'])}"
        lines.append(seg)
    lines.append("")
    lines.append("【硬性契约】函数需要 value 而没给、格式不对、或给无参函数挂了目标输入，"
                 "后端会直接拦截或剔除该条；请按上面的格式给全参数。")
    return "\n".join(lines)


def mistake_notes(fn: str) -> list[str]:
    c = contract(fn)
    if not c:
        return []
    out = []
    if c["mistake"]:
        out.append(c["mistake"])
    if c["needs_value"]:
        out.append(f"Value = {value_label(c['fmt'])}" + (f"（示例 {value_example(c['fmt'])}）" if value_example(c['fmt']) else ""))
    if c["replacement"]:
        out.append(f"切到指定输入请用 {'/'.join(c['replacement'])}")
    return out
