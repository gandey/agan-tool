"""Stream Deck 配置生成：由输入源生成按钮映射表（JSON，可后续转成 .streamDeckProfile）。"""
from __future__ import annotations

from .schema import VmixInput, DynamicSource


def build_buttons(inputs: list[VmixInput], dynamics: list[DynamicSource]) -> dict:
    """生成按钮映射：常规输入一个按钮一个源，动态源一个按钮一条数据。"""
    buttons = []
    for i in inputs:
        buttons.append({
            "index": len(buttons),
            "label": i.title,
            "type": "input",
            "action": {"function": "Cut", "input": i.number},
            "hint": i.type,
        })
    for d in dynamics:
        for idx, row in enumerate(d.rows):
            label = row.get("显示名称") or row.get("标题") or f"第{idx+1}条"
            buttons.append({
                "index": len(buttons),
                "label": label,
                "type": "dynamic",
                "action": {"function": "SetText", "input": d.vmix_input_number, "row": idx},
                "hint": d.title,
            })
    return {
        "version": 1,
        "profile": "escaleta-auto",
        "button_count": len(buttons),
        "buttons": buttons,
    }
