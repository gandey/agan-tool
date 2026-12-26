"""Excel 动态数据源：人名条等「一个源 + 多行数据」的读写。"""
from __future__ import annotations

import csv as _csv
import io
import json
import re
from pathlib import Path
from typing import Optional

from openpyxl import Workbook, load_workbook

from .schema import DynamicSource
from .status_client import send_command

TEMPLATE_HEADERS = ["显示名称", "标题", "单位"]
TEMPLATE_ROWS = [
    ["张三", "总经理", "示例公司"],
    ["李四", "技术总监", "示例公司"],
]


def ensure_template(path: Path) -> bool:
    """若 Excel 不存在则生成带示例行的模板。返回是否为新建。"""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "人名条"
    ws.append(TEMPLATE_HEADERS)
    for row in TEMPLATE_ROWS:
        ws.append(row)
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 20
    wb.save(path)
    return True


def read_rows(path: Path) -> list[dict]:
    """读取 Excel 数据行，返回字典列表。CSV 也做防御性支持，避免误绑时报错。"""
    if not path.exists():
        return []
    if path.suffix.lower() == ".csv":
        import csv as _csv
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            raw = [r for r in _csv.reader(f) if r]
        headers = [f"列{i+1}" for i in range(max((len(r) for r in raw), default=2))]
        return [{headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))}
                for r in raw]
    wb = load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return []
    headers = [str(c).strip() if c is not None else f"列{i+1}" for i, c in enumerate(rows[0])]
    result = []
    for row in rows[1:]:
        if not any(c is not None and str(c).strip() for c in row):
            continue
        result.append({
            headers[i]: ("" if i >= len(row) or row[i] is None else str(row[i]).strip())
            for i in range(len(headers))
        })
    return result


def ensure_named_template(path: Path, fields: list[str]) -> bool:
    """按标题源的真实字段名生成 Excel 模板（列名 = 字段名）。返回是否新建。"""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = fields if fields else list(TEMPLATE_HEADERS)
    demo = []
    for i in range(2):
        demo.append([
            (f"人名{i+1}" if ("Headline" in h or "Name" in h or j == 0) else f"副标题{i+1}")
            for j, h in enumerate(headers)
        ])
    wb = Workbook()
    ws = wb.active
    ws.title = "人名条"
    ws.append(headers)
    for row in demo:
        ws.append(row)
    for col in range(1, len(headers) + 1):
        ws.column_dimensions[chr(64 + col) if col <= 26 else "A"].width = 20
    wb.save(path)
    return True


def refresh_dynamics(root: Path, dynamics: list[DynamicSource]) -> list[DynamicSource]:
    """为每个动态源确保模板存在并读回内容。"""
    for d in dynamics:
        path = root / d.excel_relpath
        if d.fields:
            ensure_named_template(path, d.fields)
        else:
            ensure_template(path)
        d.rows = read_rows(path)
        if d.selected_index >= len(d.rows):
            d.selected_index = 0
    return dynamics


def discover_title_sources(root: Path, get_inputs_fn, get_fields_fn,
                           existing: list[DynamicSource]) -> list[DynamicSource]:
    """从 vMix 真实标题源（GT/Xaml/Title）发现/补齐动态数据源。

    对每个标题源：以源名为文件名在项目根目录生成/复用一个 Excel 模板，
    列头 = 该源可写的文本字段。已存在的绑定（按 vmix_key / number）保持不变，
    只保留当前 vMix 中仍存在的源。
    """
    title_types = {"GT", "Xaml", "Title", "PowerPoint"}
    current = [i for i in get_inputs_fn() if i.get("type") in title_types]
    by_key = {d.vmix_key: d for d in existing if d.vmix_key}
    by_num = {str(d.vmix_input_number): d for d in existing}
    result: list[DynamicSource] = []
    for inp in current:
        number = str(inp.get("number", ""))
        key = inp.get("key", "")
        title = inp.get("title", "") or f"标题源{number}"
        d = by_key.get(key) or by_num.get(number)
        if d is None:
            stem = Path(title).stem or f"标题源{number}"
            safe = "".join(c for c in stem if c not in '\\/:*?"<>|').strip() or f"标题源{number}"
            fields = get_fields_fn(number)
            d = DynamicSource(
                key=f"gt_{number}", title=title,
                excel_relpath=f"{safe}.xlsx",
                vmix_input_number=int(number) if number.isdigit() else 0,
                vmix_key=key, fields=fields,
            )
        d.vmix_input_number = int(number) if number.isdigit() else d.vmix_input_number
        d.vmix_key = key or d.vmix_key
        # 标题源在 vMix 里被改名后，显示名跟随最新标题；已生成的 Excel 文件名（excel_relpath）保持不变
        if title:
            d.title = title
        if not d.fields:
            d.fields = get_fields_fn(number)
        result.append(d)
    return result


def apply_row_to_vmix(d: DynamicSource, row: dict) -> dict:
    """把一个数据行写回标题源：每一列对应 vMix 的一个文本字段（SetText）。

    Excel 列名若与源的字段名一致，直接按字段名写；否则按字段顺序一一对应。
    返回每个字段的写入结果，供前端展示。
    """
    fields = d.fields or list(row.keys())
    results = []
    values = list(row.values())
    for idx, field in enumerate(fields):
        if field in row:
            value = str(row[field])
        elif idx < len(values):
            value = str(values[idx])
        else:
            value = ""
        ok, resp = send_command("SetText", {
            "Input": str(d.vmix_input_number),
            "SelectedName": field,
            "Value": value,
        })
        results.append({"field": field, "value": value, "ok": ok, "resp": resp[:80]})
    return {"input": d.vmix_input_number, "applied": results,
            "ok": all(r["ok"] for r in results) if results else False}


CSV_NAME = "人名条.csv"
_HEADER_WORDS = {
    "headline.text", "description.text", "headline", "description",
    "姓名", "名字", "人名", "名称", "显示名称", "单位", "职务", "职称", "部门", "标题",
}

FULLWIDTH_SPACE = "\u3000"


class ParseError(ValueError):
    """粘贴文本无法解析成人名记录。"""


# ---------- 人名条文本：姓名补宽对齐 + 目标列拼装 ----------

def display_width(s: str) -> float:
    """估算显示宽度（em）：汉字/全角符号 1，其余 0.5。"""
    return sum(1.0 if ord(c) >= 0x2E80 else 0.5 for c in (s or ""))


def pad_name_width(name: str, target: float = 3.0) -> str:
    """把不足 3 个字宽的姓名用全角空格补齐（2 字姓名 → 与 3 字姓名同宽，职称列对齐）。"""
    name = (name or "").strip()
    if not name:
        return ""
    w = display_width(name)
    if w >= target - 1e-6:
        return name
    pad = target - w
    full = int(pad)
    rest = pad - full
    return name + FULLWIDTH_SPACE * full + (" " if rest >= 0.5 - 1e-6 else "")


def compose_headline(name: str, role: str = "") -> str:
    """人名条主文本 = 姓名（2 字补宽到 3 字）+ 两个空格 + 职称。

    与 vMix 人名条现有写法一致，如「王小明  主任医师」「张三　  主任医师」。
    """
    name = (name or "").strip()
    role = (role or "").strip()
    if not name:
        return role
    if not role:
        return name
    return f"{pad_name_width(name)}  {role}"


_DESC_FIELDS = ("description", "desc", "subtitle", "副标题", "副文本")
_HEADLINE_FIELDS = ("headline", "主标题", "主文本")
_NAME_FIELDS = ("姓名", "名字", "name")
_GENDER_FIELDS = ("性别", "gender", "sex")
_ROLE_FIELDS = ("职称", "职务", "职位", "头衔", "role", "job", "position")
_ORG_FIELDS = ("单位", "公司", "机构", "部门", "org", "company", "dept", "corp")


def _field_kind(field: str) -> str:
    f = (field or "").strip().lower()
    if any(k in f for k in _DESC_FIELDS):
        return "description"
    if any(k in f for k in _HEADLINE_FIELDS):
        return "headline"
    if any(k in f for k in _GENDER_FIELDS):
        return "gender"
    if any(k in f for k in _NAME_FIELDS):
        return "name"
    if any(k in f for k in _ROLE_FIELDS):
        return "role"
    if any(k in f for k in _ORG_FIELDS):
        return "org"
    return "unknown"


def rows_for_fields(fields: list[str], people: list[dict]) -> list[list[str]]:
    """按目标源的字段把人物记录排成 CSV 行。

    常见人名条 GT/Xaml 只有「Headline.Text + Description.Text」两列：
    主文本 = 姓名 + 职称（姓名 2 字自动补宽到 3 字），副文本 = 单位。
    若目标源列名本身就是「姓名 / 性别 / 职称 / 单位」这类独立字段，则逐列直填。
    """
    clean = [str(f) for f in (fields or []) if str(f).strip()] or ["Headline.Text", "Description.Text"]
    kinds = [_field_kind(f) for f in clean]
    composite = len(clean) == 2 and (
        (kinds[0] == "headline" and kinds[1] == "description")
        or all(k == "unknown" for k in kinds)
    )
    has_role_col = "role" in kinds
    has_org_col = "org" in kinds
    rows: list[list[str]] = []
    for p in people:
        name = (p.get("name") or "").strip()
        role = (p.get("role") or "").strip()
        org = (p.get("org") or "").strip()
        gender = (p.get("gender") or "").strip()
        if composite:
            rows.append([compose_headline(name, role), org])
            continue
        used: set[str] = set()
        row: list[str] = []
        for kind in kinds:
            if kind == "headline":
                row.append(compose_headline(name, "" if has_role_col else role))
            elif kind == "name":
                row.append(name); used.add("name")
            elif kind == "gender":
                row.append(gender); used.add("gender")
            elif kind == "role":
                row.append(role); used.add("role")
            elif kind == "org":
                row.append(org); used.add("org")
            elif kind == "description":
                if has_role_col and not has_org_col:
                    row.append(role); used.add("role")
                else:
                    row.append(org); used.add("org")
            else:
                for ck, cv in (("name", name), ("role", role), ("org", org), ("gender", gender)):
                    if cv and ck not in used:
                        used.add(ck); row.append(cv); break
                else:
                    row.append("")
        rows.append(row)
    return rows


# ---------- 大模型解析粘贴文本 ----------

_LLM_SYSTEM = """你是直播字幕（人名条）的数据整理助手。用户会粘贴一段来宾名单，可能来自 Excel / Word / 微信，格式凌乱：制表符/逗号/空格分隔、含表头或序号、姓名与职称写在一起、或整段自由文本。
请逐人整理，只输出一个 JSON 对象，不要解释，不要 markdown 代码块：
{"people":[{"name":"姓名","gender":"男或女或空","role":"职称/职务/头衔","org":"具体单位/机构"}]}
规则：
1. 只提取文本中真实存在的人；表头、序号、备注、性别都不能写进姓名、职称或单位。
2. 性别只放 gender（男 / 女），原文没有就留空字符串。
3. 原文把姓名和职称写在一起（如「张三  主任医师」）时拆开：name=张三，role=主任医师。
4. 自由文本如「陈立群 男 主任医师 心血管内科 XX市人民医院」：name=陈立群，gender=男，role=主任医师 心血管内科，org=XX市人民医院。
5. 职称/科室放 role，具体单位/机构放 org。
6. 不要改写、不要编造：原文没有的信息一律填空字符串 ""。
7. 保持原始顺序，不要漏人。"""

_ALIASES = {
    "name": ("name", "姓名", "名字", "full_name", "fullname"),
    "gender": ("gender", "sex", "性别"),
    "role": ("role", "title", "job", "position", "职称", "职务", "职位", "头衔"),
    "org": ("org", "organization", "company", "unit", "department", "dept", "单位", "工作单位", "所在单位", "机构", "部门"),
}
_GENDER_MAP = {"男": "男", "女": "女", "男性": "男", "女性": "女", "m": "男", "f": "女", "male": "男", "female": "女"}


def _normalize_gender(v: str) -> str:
    t = (v or "").strip()
    return _GENDER_MAP.get(t.lower(), t if t in ("男", "女") else "")


def _normalize_person(raw) -> Optional[dict]:
    if isinstance(raw, str):
        raw = {"name": raw}
    if not isinstance(raw, dict):
        return None
    low = {str(k).strip().lower(): v for k, v in raw.items()}

    def pick(key: str) -> str:
        for alias in _ALIASES[key]:
            v = low.get(alias.lower())
            if v in (None, "", [], {}):
                continue
            if isinstance(v, list):
                v = " ".join(str(x) for x in v if x not in (None, ""))
            return re.sub(r"\s+", " ", str(v)).strip()
        return ""

    name = pick("name")
    if not name:
        return None
    return {"name": name, "gender": _normalize_gender(pick("gender")),
            "role": pick("role"), "org": pick("org")}


def _load_people_json(content: str):
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    end = max(text.rfind("}"), text.rfind("]"))
    if starts and end > min(starts):
        try:
            return json.loads(text[min(starts):end + 1])
        except Exception:
            pass
    raise ParseError("AI 返回的内容不是有效 JSON")


def parse_people_with_llm(text: str) -> list[dict]:
    """让大模型从凌乱文本中提取人物（姓名/性别/职称/单位）。失败抛异常由调用方兜底。"""
    from .llm_client import _chat

    payload = (text or "").strip()
    if len(payload) > 16000:
        payload = payload[:16000]
    content = _chat([
        {"role": "system", "content": _LLM_SYSTEM},
        {"role": "user", "content": "请整理下面这段人名名单：\n\n" + payload},
    ])
    data = _load_people_json(content)
    if isinstance(data, dict):
        items = data.get("people")
        if items is None:
            items = [data] if any(str(k).lower() in ("name", "姓名") for k in data) else []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    if not isinstance(items, list):
        raise ParseError("AI 返回格式不正确")
    people = [p for p in (_normalize_person(x) for x in items) if p]
    if not people:
        raise ParseError("AI 没有识别到人名")
    return people


# ---------- 本地规则解析（AI 不可用时的兜底） ----------

_HEADER_KINDS = (
    ("name", ("姓名", "名字", "人名", "name")),
    ("gender", ("性别", "gender", "sex")),
    ("role", ("职称", "职务", "职位", "头衔", "role", "job", "position", "科室")),
    ("org", ("工作单位", "所在单位", "单位", "公司", "机构", "部门", "org", "company", "department", "dept")),
    ("ignore", ("序号", "编号", "no", "备注", "电话", "手机", "年龄", "民族", "id")),
)
_ROLE_RE = re.compile(
    r"(主任|副主任|医师|医生|护师|护士|教授|副教授|讲师|研究员|副研究员|院长|副院长|校长|副校长|"
    r"书记|副书记|经理|总监|董事长|总经理|部长|局长|处长|科长|所长|馆长|队长|主席|秘书长|理事|"
    r"干事|委员|老师|教师|工程师|技师|律师|会计师|编辑|记者|主持|演员|导演|作家|院士|专家|顾问|"
    r"组长|站长|村长|镇长|县长|市长|省长|导师|科员|秘书|翻译|教练|药剂师|检验师|护士长)"
)
_ORG_STRONG = ("医院", "卫生院", "大学", "学院", "学校", "公司", "集团", "中心", "研究所", "研究院",
               "委员会", "政府", "管理局", "公安局", "法院", "检察院", "协会", "学会", "基金会",
               "银行", "出版社", "事务所", "工作室", "电视台", "日报", "单位")
_ORG_SUFFIX = ("局", "厅", "委", "办", "处", "科", "室", "部", "站", "队", "馆", "所", "院", "厂", "台", "会", "系", "组")


def _looks_role(token: str) -> bool:
    return bool(_ROLE_RE.search(token or ""))


def _looks_org(token: str) -> bool:
    t = (token or "").strip()
    if not t:
        return False
    if _looks_role(t) and not any(w in t for w in _ORG_STRONG):
        return False
    return any(w in t for w in _ORG_STRONG) or t.endswith(_ORG_SUFFIX)


def _header_kind(cell: str) -> str:
    t = re.sub(r"[\s*：:]", "", cell or "").lower()
    if not t:
        return ""
    for kind, words in _HEADER_KINDS:
        if t in words:
            return kind
    for kind, words in _HEADER_KINDS:
        if any(w in t for w in words if len(w) >= 2):
            return kind
    return ""


def _split_line_cells(line: str) -> list[str]:
    if "\t" in line:
        parts = line.split("\t")
    elif any(d in line for d in (",", "，", ";", "；", "|", "｜")):
        norm = line.replace("，", ",").replace("；", ";").replace("｜", "|")
        try:
            parts = next(_csv.reader(io.StringIO(norm), skipinitialspace=True), [])
        except Exception:
            parts = re.split(r"[,;|]", norm)
    else:
        parts = [line]
    return [str(p).strip().strip('"').strip() for p in parts if p is not None and str(p).strip()]


def _expand_cell(cell: str) -> list[str]:
    return [t for t in re.split(r"[\s\u3000]+", (cell or "").strip()) if t]


def _person_from_header_cells(cells: list[str], header: dict) -> Optional[dict]:
    rec = {"name": "", "gender": "", "role": [], "org": []}
    for idx, kind in header.items():
        val = cells[idx].strip() if idx < len(cells) else ""
        if not val:
            continue
        if kind == "role":
            rec["role"].append(val)
        elif kind == "org":
            rec["org"].append(val)
        elif kind in ("name", "gender") and not rec[kind]:
            rec[kind] = val
    return _normalize_person({
        "name": rec["name"], "gender": rec["gender"],
        "role": " ".join(rec["role"]), "org": "".join(rec["org"]),
    })


def _person_from_tokens(tokens: list[str]) -> Optional[dict]:
    toks = [re.sub(r"^[，,;；、\s]+|[,，;；、\s]+$", "", str(t)) for t in tokens]
    toks = [t for t in toks if t]
    if not toks:
        return None
    gender, name = "", ""
    rest: list[str] = []
    for t in toks:
        g = _GENDER_MAP.get(t.lower()) if len(t) <= 6 else None
        if g and not gender:
            gender = g
            continue
        if not name:
            name = t
            continue
        rest.append(t)
    if not name:
        return None
    role_parts: list[str] = []
    org = ""
    if rest:
        j = -1
        for i in range(len(rest) - 1, -1, -1):
            if _looks_org(rest[i]):
                j = i
                break
        if j >= 0:
            org = "".join(rest[j:])
            role_parts = rest[:j]
        elif len(rest) >= 2 and not _looks_role(rest[-1]) and _looks_role(rest[-2]):
            org = rest[-1]
            role_parts = rest[:-1]
        else:
            role_parts = rest
    return _normalize_person({"name": name, "gender": gender,
                              "role": " ".join(role_parts).strip(), "org": org})


_LABEL_KIND = {
    "姓名": "name", "名字": "name", "性别": "gender",
    "职称": "role", "职务": "role", "职位": "role", "头衔": "role", "科室": "role",
    "工作单位": "org", "所在单位": "org", "单位": "org", "部门": "org",
}
_LABEL_PAT = re.compile(r"(" + "|".join(sorted(_LABEL_KIND, key=len, reverse=True)) + r")\s*[:：]\s*")


def _parse_labelled_people(raw: str) -> list[dict]:
    matches = list(_LABEL_PAT.finditer(raw))
    if len(matches) < 2:
        return []
    records: list[dict] = []
    cur: Optional[dict] = None
    for idx, m in enumerate(matches):
        kind = _LABEL_KIND[m.group(1)]
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
        val = re.sub(r"[\r\n\t]+", " ", raw[m.end():end]).strip(" ，,;；、/|")
        if kind == "name" and (cur is None or cur.get("name")):
            if cur:
                records.append(cur)
            cur = {}
        if cur is None:
            cur = {}
        if kind in ("role", "org") and cur.get(kind):
            cur[kind] = (cur[kind] + " " + val).strip()
        elif not cur.get(kind):
            cur[kind] = val
    if cur:
        records.append(cur)
    return [p for p in (_normalize_person(x) for x in records) if p]


def parse_people_local(text: str) -> list[dict]:
    """本地规则解析：支持表头表格、自由文本、每行一条「姓名  职称, 单位」、字段标签块。"""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u200b", "").replace("\ufeff", "")
    labelled = _parse_labelled_people(raw)
    if labelled:
        return labelled
    out: list[dict] = []
    header: dict[int, str] = {}
    header_width = 0
    for line in (ln.strip() for ln in raw.split("\n") if ln.strip()):
        line = re.sub(r"^\s*[\d一二三四五六七八九十]+\s*[、.．)）:：]\s*", "", line).strip()
        if not line:
            continue
        cells = _split_line_cells(line)
        if not cells:
            continue
        kinds = [_header_kind(c) for c in cells]
        # 表头行：制表符/逗号分列，或空格分隔的一行列名（如「姓名 性别 职称 单位」）
        if not (sum(1 for k in kinds if k) >= max(2, len(cells) - 1) and "name" in kinds):
            if len(cells) == 1:
                rt = _expand_cell(line)
                rk = [_header_kind(t) for t in rt]
                if len(rt) >= 2 and sum(1 for k in rk if k) >= len(rt) - 1 and "name" in rk:
                    kinds, cells = rk, rt
        if sum(1 for k in kinds if k) >= max(2, len(cells) - 1) and "name" in kinds:
            header = {i: k for i, k in enumerate(kinds) if k}
            header_width = len(cells)
            continue
        if header and len(cells) >= 2 and (len(cells) == header_width or len(cells) == len(header)):
            p = _person_from_header_cells(cells, header)
        else:
            tokens: list[str] = []
            for c in cells:
                tokens.extend(_expand_cell(c))
            p = _person_from_tokens(tokens)
        if p and p.get("name"):
            out.append(p)
    return out


def parse_people(text: str) -> tuple[list[dict], bool, str]:
    """把粘贴文本解析成人物记录：优先大模型理解，失败时退回本地规则。

    返回 (people, 是否 AI 解析, 说明)。
    """
    raw = (text or "").strip()
    if not raw:
        raise ParseError("请先粘贴人名文本")
    ai_error = ""
    try:
        people = parse_people_with_llm(raw)
        if people:
            return people, True, "AI 解析"
    except Exception as e:
        ai_error = re.sub(r"\s+", " ", str(e)).strip()[:80] or e.__class__.__name__
    people = parse_people_local(raw)
    if not people:
        msg = "没有识别到人名，请检查粘贴内容"
        raise ParseError(f"{msg}（AI 不可用：{ai_error}）" if ai_error else msg)
    note = f"AI 不可用（{ai_error}），已改用本地规则解析" if ai_error else "本地规则解析"
    return people, False, note


def write_csv(path: Path, rows: list) -> None:
    """按 Vmix 数据源格式覆盖写入 CSV。

    UTF-8 无 BOM、CRLF 换行、双引号全包、无列头——
    与 vMix 自己导出的 CSV（如 人名条11.csv，形如 "张三  主任","XX医院"）保持一致。
    每行列数可不同（按目标源字段数）。
    """
    buf = io.StringIO(newline="")
    writer = _csv.writer(buf, quoting=_csv.QUOTE_ALL, lineterminator="\r\n")
    for row in rows:
        if isinstance(row, str):
            row = [row]
        writer.writerow(["" if c is None else str(c) for c in row])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buf.getvalue().encode("utf-8"))
