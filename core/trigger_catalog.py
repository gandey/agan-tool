"""vMix 触发器助手：知识库罗列 + 当前工程触发器读取 + 自然语言方案生成。

全部只读：vMix Web API (8088)、当前预设 .vmix、官方快捷键函数清单、大模型接口。
不写入 vMix、不改预设、不调用任何 vMix 快捷函数。
"""
from __future__ import annotations

import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FUNC_PATH = BASE / "config" / "trigger_functions.json"
VMIX_API = "http://127.0.0.1:8088/api"

# 触发条件（vMix 26 Triggers 官方文档）
EVENTS = [
    {"name": "OnTransitionIn", "cn": "切入时", "desc": "该输入开始向主输出转场（进入 Program）时触发", "applies": "所有输入", "tip": "最常用：切入某画面后自动上人名条/字幕"},
    {"name": "OnTransitionOut", "cn": "切出时", "desc": "该输入开始转出主输出（离开 Program）时触发", "applies": "所有输入", "tip": "常用于切走时自动关叠加、关音频"},
    {"name": "OnOverlayIn", "cn": "叠加开启时", "desc": "该输入被作为 Overlay 叠加显示时触发", "applies": "被用作叠加层的输入", "tip": "叠加层自身的入场逻辑"},
    {"name": "OnOverlayOut", "cn": "叠加关闭时", "desc": "该输入作为 Overlay 被关闭时触发", "applies": "被用作叠加层的输入", "tip": "叠加层自身的退场逻辑"},
    {"name": "OnCompletion", "cn": "播放完成时", "desc": "播放到结尾时触发（Loop 开启则不触发）", "applies": "视频 / 列表 / 照片 / PowerPoint", "tip": "片尾自动切回主画面、自动停流"},
    {"name": "OnCountdownCompleted", "cn": "倒计时归零时", "desc": "标题输入里配置的倒计时到 0 时触发", "applies": "Title（含倒计时）", "tip": "倒计时结束自动开播/切画面"},
]

# 触发器任务的字段（Value 由函数契约决定是否需要）
FIELDS = [
    {"name": "Trigger", "cn": "触发条件", "rule": "上面 6 选 1；同名触发条件按列表顺序依次执行"},
    {"name": "Function", "cn": "函数", "rule": "从 vMix 快捷函数或转场效果中选一个；转场效果对 OnTransitionIn / OnTransitionOut 无效（防循环）"},
    {"name": "Input", "cn": "目标输入", "rule": "函数作用的输入（名称或编号）；函数不需要输入时留空"},
    {"name": "Value", "cn": "数值", "rule": "官方参数含 Value 的函数必填，格式由函数契约决定（如 SetVolumeFade = 音量,毫秒）"},
    {"name": "Duration", "cn": "持续时间", "rule": "仅当函数是转场效果时有效，单位毫秒；音量渐变时长写在 Value 里"},
    {"name": "Delay", "cn": "延迟", "rule": "执行完本条后等待多少毫秒再执行下一条；最大 30000 ms（30 秒），超过会被 vMix 截断"},
]

RULES = [
    "触发器挂在「输入源」上：在 vMix 里右键输入 → Properties（属性）→ Triggers（触发器）逐条添加。",
    "每条任务 = 触发条件 + 函数 +（可选）目标输入 +（可选）持续时间 + 延迟；同一个触发条件下可加无数条，按列表顺序执行。",
    "延迟 Delay 上限 30 秒，长流程应改用 PlayList 或 Scripting，不要靠触发器串长时间任务。",
    "Delay 是「本条任务执行前等待多久」，各条按顺序累加：官方例子里第一条 Delay 5000、第二条 Delay 2000，则第一条在触发后 5 秒执行、第二条在 7 秒执行；不要把所有延迟都写成相对触发时刻的绝对时间。",
    "为防止循环，转场效果类函数（Fade / Cut / Zoom 等）在 OnTransitionIn / OnTransitionOut 上不生效。",
    "触发器只在主输入上激活；MultiView/图层叠加的子输入不触发，例外是 OnCountdownCompleted（始终触发）。",
    "OnCompletion 只对视频、列表、照片、PowerPoint 有效且必须关闭 Loop；OnCountdownCompleted 只对含倒计时的 Title 有效。",
    "触发器配置保存在当前 .vmix 预设里，添加后要保存预设；vMix 没有提供增删触发器的 Web API，所以只能给出设置方法由人工在界面里添加。",
    "函数参数以官方函数参考为准：参数含 Value 的函数必须填 Value（如 SetVolumeFade = 音量,毫秒），渐变时长不能写进 Duration；参数 None 的函数不要挂目标输入；Transition1~4 只点击转场按钮，想切到指定输入请用 ActiveInput / CutDirect。",
]

# 输出方案时的字段约束（传给大模型 + 后端校验）
_PLAN_SCHEMA = """{
  "summary": "用一句中文概括这套触发器要实现的效果",
  "steps": [
    {
      "input": "挂载触发器的输入（填当前工程里的输入名称或编号，必填）",
      "trigger": "6 个触发条件之一，英文原名，必填",
      "function": "vMix 官方快捷函数名，必填",
      "function_input": "函数作用的输入（名称或编号），官方参数不含 Input 则留空字符串",
      "value": "官方参数含 Value 时必填，按该函数的格式给（如 SetVolumeFade 填 100,5000）；不含 Value 则留空字符串",
      "duration": 0,
      "delay_ms": 0,
      "why": "这一条为什么这么设，简短中文"
    }
  ],
  "notes": ["需要人工确认或注意的事项，可为空数组"]
}"""

# 方案里不要出现「在 vMix 里怎么点」这类界面操作指引
_UI_GUIDE_RE = re.compile(r"右键|菜单|Properties|Triggers|界面里|界面中|点击|手动添加|Web\s*API|→\s*Add", re.I)


def functions() -> list[dict]:
    """官方文档解析出的 vMix 26 快捷函数全集（488 个，含分类/说明/参数）。"""
    try:
        data = json.loads(FUNC_PATH.read_text(encoding="utf-8"))
        return data.get("functions", [])
    except Exception:
        return []


def function_names() -> set[str]:
    return {f["name"] for f in functions()}


def _vmix_state() -> tuple[ET.Element | None, str]:
    try:
        with urllib.request.urlopen(VMIX_API, timeout=2.5) as r:
            return ET.fromstring(r.read()), ""
    except Exception as e:
        return None, str(e)[:120]


def _api_inputs(root: ET.Element) -> list[dict]:
    out = []
    for el in root.findall("./inputs/input"):
        out.append({
            "number": el.get("number", ""),
            "key": el.get("key", ""),
            "title": el.get("title", ""),
            "type": el.get("type", ""),
            "state": el.get("state", ""),
        })
    return out


def _parse_triggers(attr: str) -> list[dict]:
    """解析 Input@Triggers：属性值是转义过的 XML 字符串（ArrayOfInputTrigger）。"""
    if not attr or "<InputTrigger" not in attr:
        return []
    try:
        root = ET.fromstring(attr)
        out = []
        for t in root.iter():
            if t.tag.split("}")[-1] != "InputTrigger":
                continue
            item = {}
            for c in t:
                if c.text and c.text.strip():
                    item[c.tag.split("}")[-1]] = c.text.strip()
            if item:
                out.append(item)
        return out
    except Exception:
        return []


def _preset_triggers(path: str) -> tuple[list[dict], str]:
    """返回 [{key,title,type,triggers:[...]}]，并给出预设文件名。"""
    if not path:
        return [], ""
    try:
        p = Path(path)
        if not p.is_file():
            return [], p.name
        root = ET.parse(p).getroot()
        out = []
        for el in root.iter():
            if el.tag.split("}")[-1] != "Input":
                continue
            trg = el.get("Triggers") or ""
            if "<InputTrigger" in trg:
                out.append({
                    "key": el.get("Key", ""),
                    "title": el.get("Title", "") or el.get("OriginalTitle", ""),
                    "type": el.get("Type", ""),
                    "triggers": _parse_triggers(trg),
                })
        return out, p.name
    except Exception:
        return [], ""


def _preset_input_titles(path: str) -> dict[str, dict]:
    """读取预设文件里每个输入的稳定 Title / OriginalTitle（列表视频换片不会变）。"""
    if not path:
        return {}
    try:
        p = Path(path)
        if not p.is_file():
            return {}
        out: dict[str, dict] = {}
        for el in ET.parse(p).getroot().iter():
            if el.tag.split("}")[-1] != "Input":
                continue
            k = el.get("Key", "")
            if k:
                out[k] = {
                    "preset_title": el.get("Title", "") or el.get("OriginalTitle", ""),
                    "original_title": el.get("OriginalTitle", ""),
                }
        return out
    except Exception:
        return {}


def catalog() -> dict:
    """罗列所有触发器内容：事件、字段规则、函数全集、当前工程输入源与已配置触发器。"""
    root, err = _vmix_state()
    inputs = _api_inputs(root) if root is not None else []
    preset = (root.findtext("preset") or "").strip() if root is not None else ""
    ptitles = _preset_input_titles(preset)
    for i in inputs:
        meta = ptitles.get(i.get("key", ""), {})
        i["preset_title"] = meta.get("preset_title", "")
        i["original_title"] = meta.get("original_title", "")
    existing, preset_name = _preset_triggers(preset)
    aliases = {}
    try:
        from core import trigger_deploy
        aliases = trigger_deploy.sync_input_aliases(inputs)
    except Exception:
        pass
    fns = functions()
    try:
        from core import function_contracts as fc
        cs = fc.contracts()
        for f in fns:
            ct = cs.get(f.get("name", "")) or {}
            f["contract_params"] = ct.get("params", f.get("params", ""))
            f["needs_value"] = bool(ct.get("needs_value"))
            f["needs_input"] = bool(ct.get("needs_input"))
            f["value_hint"] = ct.get("value_hint", "")
            f["value_example"] = fc.value_example(ct.get("fmt")) if ct.get("needs_value") else ""
            f["semantics"] = ct.get("semantics", "")
            f["mistake"] = ct.get("mistake", "")
            f["replacement"] = ct.get("replacement", [])
    except Exception:
        pass
    cats = {}
    for f in fns:
        cats[f["cat"]] = cats.get(f["cat"], 0) + 1
    return {
        "ok": root is not None,
        "error": err,
        "events": EVENTS,
        "fields": FIELDS,
        "rules": RULES,
        "functions": fns,
        "function_count": len(fns),
        "categories": [{"name": k, "count": v} for k, v in sorted(cats.items())],
        "source": "vMix 26 Shortcut Function Reference",
        "inputs": inputs,
        "preset": preset,
        "preset_name": preset_name,
        "existing": existing,
        "existing_count": sum(len(x["triggers"]) for x in existing),
        "input_aliases": aliases,
    }


def _prompt(text: str, c: dict) -> list[dict]:
    # 给大模型的知识库：函数名 + 参数标记 + 契约知识，避免靠名字猜语义 / 漏参数
    from core import function_contracts as fc
    fn_lines = fc.fn_lines_with_contract()
    knowledge = fc.prompt_knowledge()
    inputs = "\n".join(f"  #{i['number']} {i.get('preset_title') or i['title']} ({i['type']})" for i in c["inputs"])
    events = "\n".join(f"  {e['name']} = {e['cn']}：{e['desc']}；适用 {e['applies']}" for e in c["events"])
    rules = "\n".join(f"  - {r}" for r in c["rules"])
    sys = f"""你是 vMix 26 直播导播的触发器配置专家。用户用自然语言描述一个想自动实现的效果，你要把它翻译成「在 vMix 输入源上逐条添加触发器」的设置方案。

【触发条件（只能从这里选，必须用英文原名）】
{events}

【触发器每条任务的字段】
Trigger（触发条件）、Function（函数）、Input（目标输入）、Value（数值，函数契约要求时必填）、Duration（持续时间，毫秒，仅转场效果用）、Delay（延迟，毫秒，最大 30000）。

【可用函数全集（按分类，方括号是该函数的参数要求）】只能逐字使用下面清单里的官方函数名，严禁清单外的任何名称（包括转场效果名、自造名、大小写或拼写改写）：
{fn_lines}

{knowledge}

【当前工程的输入源】只能挂载到这些输入上（用名称或编号）：
{inputs}

注意：列表视频（VideoList）当前播放片名会不断变化，必须用上面列出的稳定名称或编号，不要写某个正在播放的具体文件名。

【硬性规则】
{rules}

【输出要求】只输出一个 JSON 对象，不要任何解释文字、不要 markdown 代码块。结构如下：
{_PLAN_SCHEMA}

注意：
- steps 按实际执行顺序排列；延迟写在该条任务上，表示「执行完本条后再等多久执行下一条」。
- 需要多个输入配合时，就给多条 steps，每条 input 可以不同。
- 如果描述里有做不到的（超过 30 秒、函数不存在、输入不存在），在 notes 里说明并给出最接近的替代做法，不要强行编造。
- notes 只写参数取值、名称歧义一类的要点，不要写 vMix 界面点击路径、右键菜单、Properties / Triggers 等操作步骤。
- 不要输出流密钥、密码之类的敏感信息。"""
    return [
        {"role": "system", "content": sys},
        {"role": "user", "content": text.strip()[:2000]},
    ]


def _extract_json(reply: str) -> dict:
    s = (reply or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I).strip()
    # 只取第一个 JSON 对象
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        s = s[i:j + 1]
    return json.loads(s)


def plan(text: str) -> dict:
    """自然语言 → 一套触发器设置方法（只读生成，不写 vMix）。"""
    from core import llm_client

    c = catalog()
    if not text.strip():
        return {"ok": False, "error": "请先描述想要实现的效果"}
    try:
        reply = llm_client._chat(_prompt(text, c))
        data = _extract_json(reply)
    except Exception as e:
        msg = str(e)
        if "JSON" in msg or "Expecting" in msg or "json" in msg.lower():
            msg = "AI 返回的内容不是规范方案，请换一种说法重试"
        return {"ok": False, "error": f"AI 识别失败：{msg[:220]}", "catalog_ok": c["ok"]}

    names = function_names()
    ci_names = {}
    for _n in names:
        ci_names.setdefault(_n.lower(), _n)
    events = {e["name"] for e in EVENTS}
    by_title = {i["title"]: i for i in c["inputs"]}
    by_preset = {i["preset_title"]: i for i in c["inputs"] if i.get("preset_title")}
    by_number = {str(i["number"]): i for i in c["inputs"]}
    by_key = {i["key"]: i for i in c["inputs"] if i.get("key")}

    def norm_input(v: str) -> tuple[str, bool, dict | None]:
        """把 '#4 包装01' / '4' / '包装01' / 动态片名 统一成稳定输入名 + Key/编号。"""
        raw = (v or "").strip().strip('"').strip("'")
        if not raw:
            return "", True, None
        raw = re.sub(r"\s*[（(]#?\d+[)）]\s*$", "", raw).strip()  # '包装01 (#4)' → '包装01'
        hit = None
        m = re.match(r"^#?(\d+)\s*(.*)$", raw)
        if m:
            num, rest = m.group(1), m.group(2).strip()
            hit = by_number.get(num) or by_title.get(rest) or by_preset.get(rest)
        if not hit:
            hit = by_title.get(raw) or by_preset.get(raw) or by_key.get(raw)
        if not hit:
            # 列表换片后旧动态片名：按稳定前缀找到同一个 VideoList
            prefix = raw.split(" - ", 1)[0] if " - " in raw else ""
            if prefix:
                for i in c["inputs"]:
                    if i.get("preset_title") and raw.startswith(i["preset_title"] + " - "):
                        hit = i
                        break
                    if " - " in i["title"] and i["title"].split(" - ", 1)[0] == prefix:
                        hit = i
                        break
        if hit:
            return (hit.get("preset_title") or hit["title"]), True, hit
        return raw, False, None

    transition_names = {"Fade", "Cut", "Zoom", "Merge", "Wipe", "Slide", "Fly", "CrossZoom", "Cube", "Stinger1", "Stinger2", "Stinger3", "Stinger4"}
    steps, warnings = [], []

    def norm_fn(v: str) -> str:
        """只允许官方函数清单内的名称；大小写/空格差异自动归并到标准名。"""
        raw = str(v or "").strip()
        return raw if raw in names else ci_names.get(raw.lower(), raw)

    for idx, raw in enumerate(data.get("steps") or [], 1):
        if not isinstance(raw, dict):
            continue
        st = {
            "seq": idx,
            "input": str(raw.get("input") or "").strip(),
            "trigger": str(raw.get("trigger") or "").strip(),
            "function": norm_fn(raw.get("function")),
            "function_input": str(raw.get("function_input") or "").strip(),
            "value": str(raw.get("value") or "").strip(),
            "duration": _to_int(raw.get("duration")),
            "delay_ms": _to_int(raw.get("delay_ms")),
            "why": str(raw.get("why") or "").strip()[:200],
        }
        st["input"], ok_in, in_hit = norm_input(st["input"])
        st["function_input"], ok_fin, fin_hit = norm_input(st["function_input"])
        # 稳定标识：列表视频换片改名后，部署仍按 Key / 编号准确对应
        st["input_key"] = str(in_hit.get("key") or "") if in_hit else ""
        st["input_number"] = str(in_hit.get("number") or "") if in_hit else ""
        st["function_input_key"] = str(fin_hit.get("key") or "") if fin_hit else ""
        st["function_input_number"] = str(fin_hit.get("number") or "") if fin_hit else ""

        # 硬性拦截：非官方函数、非法触发条件、不存在的输入一律不进入方案，避免「生成得出、部署不了」
        if not st["function"] or st["function"] not in names:
            warnings.append(f"第 {idx} 条：函数「{st['function'] or '空'}」不在官方函数清单里，已剔除")
            continue
        if st["trigger"] not in events:
            warnings.append(f"第 {idx} 条：触发条件「{st['trigger'] or '空'}」不在 vMix 26 的 6 种之内，已剔除")
            continue
        if not ok_in or not in_hit:
            warnings.append(f"第 {idx} 条：挂载输入「{st['input'] or '空'}」不在当前工程，已剔除")
            continue
        if st["function_input"] and (not ok_fin or not fin_hit):
            warnings.append(f"第 {idx} 条：目标输入「{st['function_input']}」不在当前工程，已剔除")
            continue

        # ---- 函数契约校验（生成层硬兜底，规则来自 function_contracts）----
        # 自动修正可安全修的项（多余参数、把转场按钮误当切输入），致命项直接剔除并说明原因。
        from core import function_contracts as fc

        def ci_now():
            return fc.contract_issues(st["function"], st["value"], st["function_input_key"], st["trigger"])

        auto_notes: list[str] = []
        ci = ci_now()
        repl = next((x for x in ci if x["kind"] == "not_a_switch" and x.get("fix_to") in names), None)
        for issue in ci:
            k = issue["kind"]
            if k == "unexpected_input" and repl:
                continue  # 换成能接受目标输入的函数后，由新函数契约决定是否保留目标
            if k == "unexpected_input":
                st["function_input"] = st["function_input_key"] = st["function_input_number"] = ""
                auto_notes.append(f"已自动去掉 {st['function']} 的多余目标输入（官方参数不含 Input）")
            elif k == "unexpected_value":
                st["value"] = ""
                auto_notes.append(f"已自动去掉 {st['function']} 的多余 Value（官方参数不含 Value）")
            elif k == "not_a_switch" and issue.get("fix_to") in names:
                old = st["function"]
                st["function"] = issue["fix_to"]
                auto_notes.append(f"已把 {old} 改为 {st['function']}（{old} 只点击转场按钮，不能切到指定输入）")
        fatal = [x for x in ci_now() if x["level"] == "block"]
        if fatal:
            warnings.append(f"第 {idx} 条：" + "；".join(x["detail"] for x in fatal) + "，已剔除")
            continue
        checks = auto_notes + [x["detail"] for x in ci_now() if x["level"] == "warn"]
        if st["delay_ms"] > 30000:
            st["delay_ms"] = 30000
            checks.append("延迟超过 30 秒，已按 vMix 上限截为 30000 ms")
        if st["trigger"] in ("OnTransitionIn", "OnTransitionOut") and st["function"] in transition_names:
            checks.append("转场效果在切入/切出触发条件上无效（vMix 会忽略）")
        itype = str((in_hit or {}).get("type") or "")
        if st["trigger"] == "OnCompletion" and itype and itype not in {"Video", "List", "Photo", "PowerPoint", "PPT", "Images", "VideoList"}:
            checks.append(f"OnCompletion 仅对视频/列表/照片/PPT 有效，当前输入类型为 {itype}")
        if st["trigger"] == "OnCountdownCompleted" and itype and itype.lower() not in ("title", "colour"):
            checks.append(f"OnCountdownCompleted 只对含倒计时的 Title 有效，当前输入类型为 {itype}")
        st["seq"] = len(steps) + 1
        st["setup_line"] = _setup_line(st, c["inputs"])
        st["checks"] = checks
        if checks:
            warnings.append(f"第 {idx} 条：" + "；".join(checks))
        steps.append(st)
    if not steps:
        return {
            "ok": False,
            "error": "AI 生成的条目没有一条符合官方函数与当前工程输入，已全部拦截；请换一种说法重试",
            "warnings": warnings,
            "catalog_ok": c["ok"],
        }
    return {
        "ok": True,
        "summary": str(data.get("summary") or "").strip()[:400],
        "steps": steps,
        "notes": [str(x)[:300] for x in (data.get("notes") or []) if not _UI_GUIDE_RE.search(str(x))],
        "warnings": warnings,
        "model": llm_client.load_config().get("model", ""),
        "input_text": text.strip()[:500],
        "preset_name": c["preset_name"],
        "input_count": len(c["inputs"]),
        "function_count": c["function_count"],
    }


def _setup_line(st: dict, inputs: list[dict]) -> str:
    """紧凑设置串：触发条件 - 函数 - 目标输入(编号 名称) - 持续时间(无则延迟) [· 值 ...]。
    由后端按校验过的字段拼出，不交给大模型生成，保证与方案里其它字段一致。"""
    fi = st.get("function_input") or ""
    if fi:
        hit = next((i for i in inputs if i["title"] == fi), None)
        seg = f"{hit['number']} {fi}" if hit else fi
    else:
        seg = "—"
    tail = st.get("duration") or st.get("delay_ms") or 0
    line = f"{st.get('trigger') or '—'} - {st.get('function') or '—'} - {seg} - {tail}"
    v = str(st.get("value") or "").strip()
    return line + (f" · 值 {v}" if v else "")


def _to_int(v, default: int = 0) -> int:
    try:
        return max(0, int(float(v)))
    except Exception:
        return default
