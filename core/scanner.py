"""文件夹扫描：根目录 = 单独播放，子文件夹 = 循环组。"""
from __future__ import annotations

import os
from pathlib import Path
from collections import defaultdict

from .schema import MediaItem, LoopGroup, ScanResult, MediaKind

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".wmv", ".flv", ".mxf", ".ts"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
AUDIO_EXT = {".wav", ".mp3", ".aac", ".flac", ".ogg", ".m4a", ".wma"}
EXCEL_EXT = {".xlsx", ".xls", ".xlsm", ".csv"}
SKIP_DIRS = {"__pycache__", ".git", "node_modules"}
# 工具产物/隐藏目录（如 .escaleta-playlists、.playlists）不视为素材循环组
HIDDEN_PREFIX = "."


def _is_artifact(name: str) -> bool:
    """隐藏目录/文件（. 开头）与已知工具产物一律跳过，不进入素材清单。"""
    return name.startswith(HIDDEN_PREFIX)


def classify(path: Path) -> MediaKind:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in EXCEL_EXT:
        return "excel"
    return "other"


def make_item(path: Path, root: Path, group: str | None) -> MediaItem:
    return MediaItem(
        name=path.stem,
        filename=path.name,
        relpath=str(path.relative_to(root)).replace("\\", "/"),
        abspath=str(path),
        kind=classify(path),
        size=path.stat().st_size if path.exists() else 0,
        group=group,
    )


def scan_folder(root_str: str) -> ScanResult:
    """扫描项目文件夹，返回结构化素材清单。"""
    root = Path(root_str)
    if not root.exists() or not root.is_dir():
        raise ValueError(f"文件夹不存在：{root_str}")

    result = ScanResult(project_root=str(root))
    warnings: list[str] = []

    # 根目录文件
    for path in sorted(root.iterdir(), key=lambda p: p.name):
        if path.is_file() and not _is_artifact(path.name):
            item = make_item(path, root, None)
            if item.kind == "excel":
                result.dynamic_candidates.append(item.relpath)
            result.root_items.append(item)

    # 子文件夹 = 循环组
    for sub in sorted(root.iterdir(), key=lambda p: p.name):
        if not sub.is_dir() or sub.name in SKIP_DIRS or _is_artifact(sub.name):
            continue
        group = LoopGroup(name=sub.name)
        for path in sorted(sub.iterdir(), key=lambda p: p.name):
            if path.is_file() and not _is_artifact(path.name):
                item = make_item(path, root, sub.name)
                group.items.append(item)
                if item.kind == "excel":
                    result.dynamic_candidates.append(item.relpath)
        if group.items:
            result.loop_groups.append(group)

    # 预检：根目录重名（去扩展名后）
    seen: dict[str, str] = {}
    for item in result.root_items:
        key = item.name.lower()
        if key in seen:
            warnings.append(f"根目录重名：{seen[key]} / {item.filename}")
        else:
            seen[key] = item.filename

    # 预检：循环组为空
    for sub in sorted(root.iterdir(), key=lambda p: p.name):
        if sub.is_dir() and sub.name not in SKIP_DIRS and not _is_artifact(sub.name) and not any(sub.iterdir()):
            warnings.append(f"空文件夹：{sub.name}")

    result.warnings = warnings
    return result
