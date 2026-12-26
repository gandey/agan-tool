"""vMix 状态读取：适配 vMix 26 的 /api 状态 XML + 真实命令接口。"""
from __future__ import annotations

import urllib.request
import urllib.parse
from typing import Optional
import xml.etree.ElementTree as ET

from .schema import VmixStatus

API_BASE = "http://127.0.0.1:8088"


def _api_get(params: dict) -> Optional[str]:
    """调用 vMix API，返回响应文本。"""
    url = API_BASE + "/api/?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=3) as res:
            return res.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def fetch_live_status() -> Optional[VmixStatus]:
    """从真实 vMix 读取状态。未开启 Web Controller 时返回 None。"""
    try:
        with urllib.request.urlopen(API_BASE + "/api", timeout=3) as res:
            xml = res.read().decode("utf-8", errors="replace")
    except Exception:
        return None
    if "<vmix" not in xml:
        return None

    root = ET.fromstring(xml)

    def text(tag: str) -> str:
        el = root.find(tag)
        return (el.text or "").strip() if el is not None else ""

    # 输入映射：number -> title
    inputs = {}
    for inp in root.findall("./inputs/input"):
        num = inp.get("number", "")
        inputs[num] = inp.get("title", "")

    preview_num = text("preview")
    active_num = text("active")

    return VmixStatus(
        connected=True,
        recording=text("recording").lower() == "true",
        record_path="",  # vMix 状态 XML 不含录制路径，可通过扩展获取
        streaming=text("streaming").lower() == "true",
        stream_url="",   # 状态 XML 不含推流地址
        preview=inputs.get(preview_num, f"输入{preview_num}"),
        program=inputs.get(active_num, f"输入{active_num}"),
        mode="live",
    )


def get_version() -> Optional[str]:
    """读取 vMix 版本。"""
    try:
        with urllib.request.urlopen(API_BASE + "/api", timeout=3) as res:
            xml = res.read().decode("utf-8", errors="replace")
        root = ET.fromstring(xml)
        el = root.find("version")
        return el.text if el is not None else None
    except Exception:
        return None


def send_command(function: str, params: dict | None = None) -> tuple[bool, str]:
    """向 vMix 发送一条 API 命令。返回 (是否成功, 响应)。"""
    p = {"Function": function}
    if params:
        p.update(params)
    resp = _api_get(p)
    if resp is None:
        return False, "无法连接 vMix"
    return True, resp[:200]


def get_title_fields(number: str) -> list[str]:
    """读取某个标题源（GT/Xaml/Title）可写的文本字段名。

    vMix 状态 XML 中标题源的 <text index name="..."> 子节点即为字段名，
    例如 GT 模板「人名条.gtzip」有 Headline.Text、Description.Text。
    """
    try:
        with urllib.request.urlopen(API_BASE + "/api", timeout=3) as res:
            xml = res.read().decode("utf-8", "replace")
        root = ET.fromstring(xml)
        for inp in root.findall("./inputs/input"):
            if inp.get("number") == str(number):
                return [t.get("name", "") for t in inp.findall("text") if t.get("name")]
    except Exception:
        pass
    return []


def get_inputs() -> list[dict]:
    """读取当前所有输入源。"""
    try:
        with urllib.request.urlopen(API_BASE + "/api", timeout=3) as res:
            xml = res.read().decode("utf-8", errors="replace")
        root = ET.fromstring(xml)
        return [
            {
                "number": inp.get("number", ""),
                "key": inp.get("key", ""),
                "type": inp.get("type", ""),
                "title": inp.get("title", ""),
                "state": inp.get("state", ""),
                "loop": inp.get("loop", ""),
            }
            for inp in root.findall("./inputs/input")
        ]
    except Exception:
        return []
