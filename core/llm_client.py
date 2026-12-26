"""大模型客户端：保存 DeepSeek 等 OpenAI 兼容接口配置，并提供连接测试。

只负责「配置 + 测试连通」，不直接操作 vMix。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE / "config"
CONFIG_PATH = CONFIG_DIR / "llm.json"

DEFAULTS = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
    "api_key": "",
    "temperature": 0.2,
    "timeout": 40,
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        if CONFIG_PATH.is_file():
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


def save_config(patch: dict) -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    for k in ("provider", "base_url", "model", "temperature", "timeout"):
        if k in patch and patch[k] not in (None, ""):
            cfg[k] = patch[k]
    key = str(patch.get("api_key") or "").strip()
    if key:
        cfg["api_key"] = key
    elif "clear_key" in patch and patch["clear_key"]:
        cfg["api_key"] = ""
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_config()


def public_config() -> dict:
    cfg = load_config()
    key = str(cfg.get("api_key") or "")
    masked = (key[:4] + "****" + key[-4:]) if len(key) > 8 else ("****" if key else "")
    return {
        "provider": cfg.get("provider", "deepseek"),
        "base_url": cfg.get("base_url", ""),
        "model": cfg.get("model", ""),
        "temperature": cfg.get("temperature", 0.2),
        "timeout": cfg.get("timeout", 40),
        "has_key": bool(key),
        "key_mask": masked,
    }


class LlmError(RuntimeError):
    pass


def _chat(messages: list[dict], cfg: dict | None = None) -> str:
    cfg = cfg or load_config()
    key = str(cfg.get("api_key") or "").strip()
    if not key:
        raise LlmError("尚未配置 API Key，请先在「模型设置」中保存")
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise LlmError("尚未配置 API 地址")
    url = base + "/chat/completions" if not base.endswith("/chat/completions") else base
    body = {
        "model": cfg.get("model", "deepseek-chat"),
        "messages": messages,
        "temperature": float(cfg.get("temperature", 0.2)),
        "stream": False,
    }
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    try:
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout", 40))) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise LlmError(f"接口返回 HTTP {e.code}：{detail}")
    except Exception as e:
        raise LlmError(f"无法连接大模型：{e}")


def asr_transcribe(audio_bytes: bytes, filename: str = "audio.wav") -> dict:
    """调用语音识别接口（语音→文字），供动态数据源人名粘贴框的语音输入使用。

    整段音频一次上传，返回完整转写文本。支持 16 位 PCM WAV / Ogg Opus，最长 120 秒、最大 8 MiB。
    """
    cfg = load_config()
    key = str(cfg.get("api_key") or "").strip()
    if not key:
        raise LlmError("尚未配置 API Key，请先在「模型设置」中保存")
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise LlmError("尚未配置 API 地址")
    asr_url = base.split("/chat/completions")[0].rstrip("/") + "/tools/asr"

    from io import BytesIO
    boundary = "----escaletaASR" + str(int(time.time() * 1000))
    body = BytesIO()
    body.write(f"--{boundary}\r\n".encode())
    body.write(f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode())
    body.write(b"Content-Type: application/octet-stream\r\n\r\n")
    body.write(audio_bytes)
    body.write(b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())

    req = urllib.request.Request(
        asr_url,
        data=body.getvalue(),
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": "Bearer " + key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout", 40)) + 60) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise LlmError(f"语音识别接口返回 HTTP {e.code}：{detail}")
    except Exception as e:
        raise LlmError(f"无法连接语音识别接口：{e}")

    text = str(data.get("text") or "").strip()
    if not text:
        raise LlmError("未识别到语音内容，请靠近麦克风重试")
    return {"text": text, "duration_ms": data.get("duration_ms"), "request_id": data.get("request_id")}


def test_connection() -> dict:
    t0 = time.time()
    try:
        reply = _chat([{"role": "user", "content": "回复 OK 两个字母即可。"}])
        return {"ok": True, "latency_ms": int((time.time() - t0) * 1000), "reply": (reply or "").strip()[:60]}
    except LlmError as e:
        return {"ok": False, "error": str(e)}
