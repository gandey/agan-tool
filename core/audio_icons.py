"""音频的 Stream Deck 图标。

- 根页上的文件夹按钮（每一路勾选同步的音频，如「上场音乐」）：蓝底白色麦克风图标；
  按一下打开子菜单。
- 子菜单里的 4 个开关（M / A / B / 静音）：电灯开关风格 ——
  亮（ON）：绿色（总线已接入）/ 红色（已静音），带亮起的指示灯；
  暗（OFF）：深色底、灰色字符，指示灯熄灭。
  每个开关是「电灯开关」：点一下取反，图标随 vMix 实际状态亮 / 灭。

图标均为 144x144，按「音频源 key + 开关类型 + 状态」缓存到 .icons/。
"""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ICON_DIR = Path(__file__).resolve().parent.parent / ".icons"
ICON_SIZE = 144

# ---------- 根页文件夹按钮：麦克风图标（4 倍超采样绘制后缩小，抗锯齿） ----------

FOLDER_ICON_VER = "m2"
_SS = 4
GRAD_FOLDER = ((59, 130, 246), (29, 78, 216))      # 蓝底（上→下渐变）
BG_OUTER = (11, 15, 23)
FG_ON = (255, 255, 255)


def _render_folder_icon() -> Image.Image:
    """在 144 坐标系里画一枚蓝底圆角按键 + 白色麦克风。"""
    S = _SS
    W = ICON_SIZE * S
    fill_top, fill_bottom = GRAD_FOLDER
    im = Image.new("RGB", (W, W), BG_OUTER)

    grad = Image.new("RGB", (W, W), fill_top)
    gd = ImageDraw.Draw(grad)
    for y in range(W):
        t = y / (W - 1)
        gd.line((0, y, W, y), fill=tuple(
            int(round(fill_top[i] + (fill_bottom[i] - fill_top[i]) * t)) for i in range(3)))
    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (5 * S, 5 * S, W - 5 * S - 1, W - 5 * S - 1), radius=24 * S, fill=255)
    im.paste(grad, (0, 0), mask)

    layer = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    fg4 = FG_ON + (255,)
    # 话筒头（竖置胶囊）
    d.rounded_rectangle((56 * S, 22 * S, 88 * S, 80 * S), radius=16 * S, fill=fg4)
    # U 形托架（下半圆弧）
    d.arc((40 * S, 28 * S, 104 * S, 96 * S), start=0, end=180, fill=fg4, width=6 * S)
    # 竖杆 + 底座横条
    d.rectangle((69 * S, 94 * S, 75 * S, 114 * S), fill=fg4)
    d.rounded_rectangle((45 * S, 112 * S, 99 * S, 120 * S), radius=4 * S, fill=fg4)

    im.paste(layer, (0, 0), layer)
    return im.resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)


def audio_folder_icon() -> Path:
    """根页上音频文件夹按钮的图标：蓝底白色麦克风。"""
    out = ICON_DIR / f"audio_folder_{FOLDER_ICON_VER}.png"
    if out.is_file() and out.stat().st_size > 0:
        return out
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    _render_folder_icon().save(out, "PNG", optimize=True)
    return out


# ---------- 子菜单开关：电灯开关风格（字母 + 亮/灭指示灯） ----------

# 亮灯颜色：总线接入=绿，静音=红；暗灯统一深色底
ON_FILL = {"bus": (21, 128, 61), "mute": (185, 28, 28)}
ON_EDGE = {"bus": (74, 222, 128), "mute": (248, 113, 113)}
ON_HALO = {"bus": (22, 101, 52), "mute": (127, 29, 29)}
OFF_FILL = (30, 41, 59)
OFF_EDGE = (71, 85, 105)
OFF_TEXT = (148, 163, 184)
_LABEL = {"M": "M", "A": "A", "B": "B"}


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    names = ("msyhbd.ttc", "simhei.ttf", "arialbd.ttf") if bold else ("msyh.ttc", "simhei.ttf", "arial.ttf")
    for name in names:
        p = Path("C:/Windows/Fonts") / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                pass
    return ImageFont.load_default()


def _safe_key(source_key: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]", "_", str(source_key or "src"))
    return s[:24]


def audio_toggle_icon(source_key: str, kind: str, bus: str, on: bool) -> Path:
    """返回某个开关在指定状态下的 144x144 图标路径（已存在则直接复用）。"""
    kind = "mute" if str(kind).lower() == "mute" else "bus"
    bus = str(bus or "").upper()
    ctl = f"bus_{bus}" if kind == "bus" else "mute"
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    out = ICON_DIR / f"audio_{_safe_key(source_key)}_{ctl}_{'on' if on else 'off'}.png"
    if out.is_file() and out.stat().st_size > 0:
        return out

    if kind == "bus":
        fill = ON_FILL["bus"] if on else OFF_FILL
        edge = ON_EDGE["bus"] if on else OFF_EDGE
        halo = ON_HALO["bus"] if on else None
        glyph = _LABEL.get(bus, bus or "M")
        font = _font(76, bold=True)
    else:
        fill = ON_FILL["mute"] if on else OFF_FILL
        edge = ON_EDGE["mute"] if on else OFF_EDGE
        halo = ON_HALO["mute"] if on else None
        glyph = "静"
        font = _font(56, bold=True)

    im = Image.new("RGB", (ICON_SIZE, ICON_SIZE), (11, 15, 23))
    d = ImageDraw.Draw(im)

    # 外层按键面板
    d.rounded_rectangle((5, 5, ICON_SIZE - 5, ICON_SIZE - 5), radius=26, fill=fill, outline=edge, width=3)
    if halo is not None:
        # 亮灯时的中部光晕
        d.ellipse((22, 20, ICON_SIZE - 22, ICON_SIZE - 38), fill=halo)
        d.rounded_rectangle((13, 13, ICON_SIZE - 13, ICON_SIZE - 13), radius=20, outline=edge, width=2)

    # 主字符（略偏上，底部留给 Stream Deck 标题）
    tb = d.textbbox((0, 0), glyph, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    gx = (ICON_SIZE - tw) / 2 - tb[0]
    gy = 64 - th / 2 - tb[1]
    d.text((gx, gy), glyph, font=font, fill=(255, 255, 255) if on else OFF_TEXT)

    # 右上角指示灯（电灯开关：亮/灭）
    cx, cy, r = ICON_SIZE - 30, 30, 10
    if on:
        d.ellipse((cx - r - 5, cy - r - 5, cx + r + 5, cy + r + 5), fill=edge)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(254, 249, 195), outline=(245, 158, 11), width=2)
    else:
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(51, 65, 85), outline=(100, 116, 139), width=2)

    # 底部一条状态灯带：亮时点亮、灭时暗灰（被标题覆盖一部分也无妨）
    d.rounded_rectangle((28, ICON_SIZE - 24, ICON_SIZE - 28, ICON_SIZE - 18), radius=3,
                        fill=edge if on else (51, 65, 85))
    im.save(out, "PNG", optimize=True)
    return out
