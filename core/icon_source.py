"""为 Stream Deck 按钮生成 vMix 源预览图标。

vMix 26 提供 SnapshotInput Web API，可抓取任意输入（含叠画后的合成画面）的当前帧。
抓到的 4K PNG 经 Pillow 等比缩放、居中放到 144x144 深色画布，作为 Stream Deck 图标。
音频源没有画面，改从 vMix preset 定位音频文件，读取 PCM 采样绘制该音频专属的波形图标。
只在既没有画面也没有音频文件时，才降级为类型占位图标。
"""
from __future__ import annotations

import array
import html
import math
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

VMIX_API = "http://127.0.0.1:8088/api/?"
ICON_DIR = Path(__file__).resolve().parent.parent / ".icons"
ICON_SIZE = 144

TYPE_COLORS = {
    "Video": "#2b6cb0",
    "VideoList": "#2b6cb0",
    "Image": "#2f855a",
    "Colour": "#6b46c1",
    "GT": "#c53030",
    "Xaml": "#c53030",
    "AudioFile": "#b7791f",
    "Browser": "#319795",
}
TYPE_SHORT = {
    "Video": "VIDEO",
    "VideoList": "LIST",
    "Image": "IMAGE",
    "Colour": "COLOUR",
    "GT": "TITLE",
    "Xaml": "TITLE",
    "AudioFile": "AUDIO",
    "Browser": "WEB",
}
# 画面会变化的源：后台定时抓帧刷新图标，实现准实时预览
DYNAMIC_TYPES = {"Video", "VideoList", "Colour", "Xaml", "Browser", "Camera"}

# 抓帧临时文件按固定槽位轮转覆盖写，绝不调用 unlink：
# 1) 避免沙箱「批量删除保护」在累计 50 次删除后抛出 SystemExit 打断同步线程；
# 2) 槽位数量 > 1 避免相邻两次抓帧互相覆盖；每源一把锁防止并发抓同一源。
_SNAPSHOT_SLOTS = 4
_snapshot_state: dict[str, dict] = {}
_snapshot_locks: dict[str, threading.Lock] = {}
_snapshot_locks_guard = threading.Lock()


def _snapshot_lock(number: str) -> threading.Lock:
    with _snapshot_locks_guard:
        return _snapshot_locks.setdefault(number, threading.Lock())


def is_dynamic_source(src: dict) -> bool:
    return str(src.get("type", "")) in DYNAMIC_TYPES


def clean_title(title: str) -> str:
    """去掉文件名扩展名，让 Stream Deck 上显示「主背景」而不是「主背景.png」。"""
    t = (title or "").strip()
    return re.sub(r"\.[a-z0-9]{2,5}$", "", t, flags=re.I) or t


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("msyh.ttc", "simhei.ttf", "arial.ttf"):
        p = Path("C:/Windows/Fonts") / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                pass
    return ImageFont.load_default()


def placeholder_icon(label: str, src_type: str = "") -> Path:
    """最后兜底：无画面且找不到音频文件时的类型占位图标。"""
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", label or src_type or "src")[:24]
    out = ICON_DIR / f"placeholder_{safe}.png"
    color = TYPE_COLORS.get(src_type, "#4a5568")
    im = Image.new("RGB", (ICON_SIZE, ICON_SIZE), "#1a202c")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((10, 10, ICON_SIZE - 10, ICON_SIZE - 10), radius=16, fill=color)
    short = TYPE_SHORT.get(src_type, "VMIX")
    f = _font(22)
    bbox = d.textbbox((0, 0), short, font=f)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((ICON_SIZE - tw) / 2, (ICON_SIZE - th) / 2 - 6), short, fill="#ffffff", font=f)
    im.save(out, "PNG", optimize=True)
    return out


def _is_blank(im: Image.Image) -> bool:
    """近全黑视为无画面（纯音频源等）；全白是人名条透明背景，属正常画面。"""
    rgb = im.convert("RGB")
    return all(mn < 8 and mx < 8 for mn, mx in rgb.getextrema())


def _fit_square(src_im: Image.Image) -> Image.Image:
    """等比缩放并居中到 144x144 深色画布，保留完整 16:9 画面（含底部人名条）。"""
    im = src_im.convert("RGB")
    im.thumbnail((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (ICON_SIZE, ICON_SIZE), "#11151c")
    x = (ICON_SIZE - im.width) // 2
    y = (ICON_SIZE - im.height) // 2
    canvas.paste(im, (x, y))
    return canvas


# ---------- 音频源：定位文件 + 绘制真实波形 ----------

def _vmix_preset_path() -> Path | None:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8088/api", timeout=5) as r:
            xml = r.read().decode("utf-8", "replace")
        m = re.search(r"<preset>(.*?)</preset>", xml, re.S)
        if m:
            p = Path(html.unescape(m.group(1).strip()))
            return p if p.exists() else None
    except Exception:
        pass
    return None


def _preset_file_map() -> dict[str, str]:
    """从当前 vMix preset 读取 Key -> 源文件路径（preset 中 Input 节点的文本）。"""
    p = _vmix_preset_path()
    if not p:
        return {}
    try:
        root = ET.parse(p).getroot()
        return {
            e.get("Key"): (e.text or "").strip()
            for e in root.findall("Input")
            if e.get("Key") and (e.text or "").strip()
        }
    except Exception:
        return {}


def _find_media_file(src: dict) -> Path | None:
    """按 vMix preset 路径或源标题定位源文件（图片/音频/视频等）。"""
    key = str(src.get("key", "")).strip()
    title = str(src.get("title", "")).strip()
    preset = _vmix_preset_path()
    mapped = _preset_file_map().get(key, "")
    if mapped:
        p = Path(mapped)
        if p.is_file():
            return p
    if title:
        home = Path.home()
        roots = [
            preset.parent if preset else None,
            home / "Desktop" / "20261223直播项目",
            home / "Music",
            home / "Desktop",
            home / "Downloads",
        ]
        for root in roots:
            if not root or not root.is_dir():
                continue
            direct = root / title
            if direct.is_file():
                return direct
            try:
                hit = next(root.glob(title), None)
                if hit and hit.is_file():
                    return hit
            except Exception:
                pass
    return None


def image_original_icon(src: dict) -> Path | None:
    """Image 源直接用项目里的原图做图标（不经 vMix 截图）。"""
    number = str(src.get("number", "")).strip()
    path = _find_media_file(src)
    if not number or not path:
        return None
    try:
        with Image.open(path) as im:
            im.load()
            ICON_DIR.mkdir(parents=True, exist_ok=True)
            out = ICON_DIR / f"src_{number}.png"
            _fit_square(im).save(out, "PNG", optimize=True)
            return out
    except Exception:
        return None


def _wave_peaks(path: Path, bars: int = 44) -> list[float]:
    """读取 PCM WAV，返回归一化后的每组音量峰值（0~1）。"""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            return []
        ch, total = w.getnchannels(), w.getnframes()
        raw = w.readframes(total)
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    if ch > 1:
        samples = samples[::ch]
    if not samples:
        return []
    chunk = max(1, len(samples) // bars)
    peaks = []
    for i in range(bars):
        seg = samples[i * chunk:(i + 1) * chunk]
        if not seg:
            peaks.append(0.0)
            continue
        step = max(1, len(seg) // 1500)
        sub = seg[::step]
        peaks.append(math.sqrt(sum(float(x) * x for x in sub) / len(sub)) / 32768.0)
    lo, mx = min(peaks), max(peaks)
    span = mx - lo
    if span > 1e-6:
        return [0.12 + 0.88 * (p - lo) / span for p in peaks]
    return [0.55] * bars


def audio_wave_icon(audio_path: Path, number: str) -> Path | None:
    """按音频文件真实波形绘制 144x144 图标（深色底 + 金色对称音波）。"""
    peaks = _wave_peaks(audio_path)
    if not peaks:
        return None
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    out = ICON_DIR / f"src_{number}.png"
    im = Image.new("RGB", (ICON_SIZE, ICON_SIZE))
    d = ImageDraw.Draw(im)
    # 深色渐变背景
    for y in range(ICON_SIZE):
        t = y / (ICON_SIZE - 1)
        d.line((0, y, ICON_SIZE, y), fill=(int(18 + 14 * t), int(26 + 18 * t), int(40 + 24 * t)))
    for x in range(0, ICON_SIZE, 18):
        d.line((x, 0, x, ICON_SIZE), fill=(34, 46, 62))
    # 波形（居上，给底部标题留出空间）
    cy = 62
    d.line((6, cy, ICON_SIZE - 6, cy), fill=(92, 72, 40), width=1)
    bars = len(peaks)
    step = (ICON_SIZE - 20) / bars
    for i, p in enumerate(peaks):
        h = max(2, int(p * 38))
        x = int(10 + i * step)
        w = max(1, int(step - 1))
        color = (int(225 + 30 * p), int(140 + 60 * p), int(55 + 40 * p))
        d.rounded_rectangle((x, cy - h, x + w, cy + h), radius=1, fill=color)
    im.save(out, "PNG", optimize=True)
    return out


def icon_for_source(src: dict) -> Path | None:
    """生成 144x144 图标：图片用原图、音频用波形、动态源抓 vMix 当前帧。"""
    number = str(src.get("number", "")).strip()
    if not number:
        return None
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    src_type = str(src.get("type", ""))
    if src_type.startswith("Audio"):
        audio = _find_media_file(src)
        if audio:
            wave_icon = audio_wave_icon(audio, number)
            if wave_icon:
                return wave_icon
        return placeholder_icon(clean_title(src.get("title", "")), src_type)
    if src_type == "Image":
        orig = image_original_icon(src)
        if orig:
            return orig

    out = ICON_DIR / f"src_{number}.png"
    # 固定槽位轮转覆盖写：不删除临时文件，按 mtime_ns/size 判断 vMix 异步写盘完成
    with _snapshot_lock(number):
        state = _snapshot_state.get(number)
        if state is None:
            state = {"slot": 0, "mtime_ns": 0, "size": 0}
        raw = ICON_DIR / f"_raw_{number}_{state['slot']}.png"
        prev_mtime_ns = state["mtime_ns"]
        prev_size = state["size"]
        if not prev_mtime_ns and raw.exists():
            st = raw.stat()
            prev_mtime_ns, prev_size = st.st_mtime_ns, st.st_size
        try:
            q = urllib.parse.urlencode({
                "Function": "SnapshotInput",
                "Input": number,
                "Value": str(raw).replace("\\", "/"),
            })
            with urllib.request.urlopen(VMIX_API + q, timeout=10) as r:
                if r.status != 200:
                    return None
            last_sig = None
            stable = 0
            final_sig = None
            for _ in range(30):
                if raw.exists():
                    st = raw.stat()
                    sig = (st.st_mtime_ns, st.st_size)
                    changed = (st.st_mtime_ns > prev_mtime_ns) or (st.st_size != prev_size)
                    if changed and st.st_size > 0 and sig == last_sig:
                        stable += 1
                        if stable >= 2:
                            final_sig = sig
                            break
                    else:
                        stable = 0
                    last_sig = sig
                time.sleep(0.12)
            if final_sig is None:
                # 超时未检测到新帧：已有有效旧帧则沿用，否则视为无画面
                if not raw.exists() or raw.stat().st_size == 0:
                    return None
                final_sig = (raw.stat().st_mtime_ns, raw.stat().st_size)
            _snapshot_state[number] = {
                "slot": (state["slot"] + 1) % _SNAPSHOT_SLOTS,
                "mtime_ns": final_sig[0],
                "size": final_sig[1],
            }
            with Image.open(raw) as im:
                im.load()
                if _is_blank(im):
                    # 无画面的源：若背后有音频文件，画该音频的真实波形
                    audio = _find_media_file(src)
                    if audio:
                        wave_icon = audio_wave_icon(audio, number)
                        if wave_icon:
                            return wave_icon
                    return placeholder_icon(clean_title(src.get("title", "")), src_type)
                _fit_square(im).save(out, "PNG", optimize=True)
            return out
        except Exception:
            return placeholder_icon(clean_title(src.get("title", "")), src_type)
