"""Stream Deck 按钮动作配置：视频源全局默认动作、逐源覆盖，以及音频子菜单按钮的勾选列表。"""
from __future__ import annotations

import json
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE / "config" / "sd_config.json"

VALID_ACTIONS = {"cut", "preview"}


def _keys(value) -> list[str]:
    """勾选列表归一化：去空、去重、保持顺序。"""
    out: list[str] = []
    for k in value if isinstance(value, list) else []:
        s = str(k or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def load() -> dict:
    try:
        if CONFIG_PATH.is_file():
            d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {
                    "default_action": d.get("default_action", "cut")
                    if d.get("default_action") in VALID_ACTIONS else "cut",
                    "per_source": d.get("per_source") or {},
                    "selected_keys": _keys(d.get("selected_keys")),
                    "audio_selected": _keys(d.get("audio_selected")),
                }
    except Exception:
        pass
    return {"default_action": "cut", "per_source": {}, "selected_keys": [], "audio_selected": []}


def set_selected_keys(keys: list[str]) -> None:
    data = load()
    data["selected_keys"] = _keys(keys)
    save(data)


def set_audio_selected(keys: list[str]) -> list[str]:
    """保存音频面板勾选「上 Stream Deck」的音频源 key 列表。"""
    data = load()
    data["audio_selected"] = _keys(keys)
    save(data)
    return data["audio_selected"]


def save(data: dict) -> dict:
    prev = load()
    cfg = {
        "default_action": data.get("default_action", "cut")
        if data.get("default_action") in VALID_ACTIONS else "cut",
        "per_source": {
            k: v for k, v in (data.get("per_source") or {}).items()
            if isinstance(v, dict) and v.get("type") in VALID_ACTIONS
        },
        "selected_keys": _keys(data["selected_keys"]) if "selected_keys" in data else prev.get("selected_keys", []),
        "audio_selected": _keys(data["audio_selected"]) if "audio_selected" in data else prev.get("audio_selected", []),
    }
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def action_for(key: str, cfg: dict | None = None) -> dict:
    cfg = cfg or load()
    spec = cfg.get("per_source", {}).get(str(key))
    if isinstance(spec, dict) and spec.get("type") in VALID_ACTIONS:
        return spec
    return {"type": cfg.get("default_action", "cut")}
