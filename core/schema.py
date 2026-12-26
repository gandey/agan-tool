"""统一数据契约：素材清单、步骤、vMix 输入、状态面板。"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional, Literal
from pathlib import Path

MediaKind = Literal["video", "image", "audio", "excel", "other"]
PlayMode = Literal["single", "loop", "dynamic"]
InputType = Literal["Video", "Image", "AudioFile", "List", "VideoList", "Title"]


@dataclass
class MediaItem:
    """一个素材文件。"""
    name: str                    # 文件名（不含扩展名）
    filename: str                # 完整文件名
    relpath: str                 # 相对项目根目录的路径
    abspath: str                 # 绝对路径
    kind: MediaKind              # 类型
    size: int = 0                # 字节
    duration: Optional[float] = None  # 秒（视频/音频）
    group: Optional[str] = None  # 所属循环组（子文件夹名），None 表示根目录单独播放

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class LoopGroup:
    """一个循环组：子文件夹内的素材按顺序循环播放。"""
    name: str                    # 子文件夹名
    items: list[MediaItem] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "items": [i.to_dict() for i in self.items],
            "count": len(self.items),
        }


@dataclass
class VmixInput:
    """一条 vMix 输入源定义。"""
    number: int                  # 输入编号
    type: InputType              # Video / Image / AudioFile / List / Title
    title: str                   # 显示名称
    source: str                  # 文件路径或数据源标识
    loop: bool = False
    group: Optional[str] = None  # 关联循环组
    dynamic_key: Optional[str] = None  # 关联动态数据源（人名条等）
    source_ref: Optional[str] = None   # 对应的单条素材 relpath

    @property
    def local_id(self) -> str:
        """本地素材的稳定标识（用于逐条同步/删除映射）。"""
        if self.dynamic_key:
            return "dyn:" + self.dynamic_key
        if self.group:
            return "group:" + self.group
        return "file:" + (self.source_ref or self.title)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["local_id"] = self.local_id
        return d


@dataclass
class DynamicSource:
    """动态数据源（人名条等）：一个 vMix 标题源 + 多行 Excel 数据。"""
    key: str                     # 唯一标识，如 "gt_6"
    title: str                   # 源名称，如 "人名条"
    excel_relpath: str           # 对应 Excel 文件相对路径
    vmix_input_number: int       # 绑定的 vMix 输入编号
    rows: list[dict] = field(default_factory=list)  # 读取到的数据行
    selected_index: int = 0      # 当前选中的行
    vmix_key: str = ""           # 绑定的 vMix 源 GUID（真实源，稳定）
    fields: list[str] = field(default_factory=list)  # 该标题源可写文本字段，如 Headline.Text

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ScanResult:
    """一次文件夹扫描的结果。"""
    project_root: str
    root_items: list[MediaItem] = field(default_factory=list)
    loop_groups: list[LoopGroup] = field(default_factory=list)
    dynamic_candidates: list[str] = field(default_factory=list)  # Excel 文件 relpath
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "project_root": self.project_root,
            "root_items": [i.to_dict() for i in self.root_items],
            "loop_groups": [g.to_dict() for g in self.loop_groups],
            "dynamic_candidates": self.dynamic_candidates,
            "warnings": self.warnings,
            "summary": {
                "root_count": len(self.root_items),
                "group_count": len(self.loop_groups),
                "group_items": sum(len(g.items) for g in self.loop_groups),
            },
        }


@dataclass
class VmixStatus:
    """vMix 运行状态（面板展示）。"""
    connected: bool = False
    recording: bool = False
    record_path: str = ""
    streaming: bool = False
    stream_url: str = ""
    preview: str = ""
    program: str = ""
    mode: Literal["mock", "live"] = "mock"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProjectState:
    """一个项目的完整状态。"""
    name: str
    root: str
    scan: Optional[ScanResult] = None
    inputs: list[VmixInput] = field(default_factory=list)
    dynamics: list[DynamicSource] = field(default_factory=list)
    status: VmixStatus = field(default_factory=VmixStatus)
    # 本地素材 local_id -> vMix 源信息（key/number/title），逐条同步时写入
    synced: dict[str, dict] = field(default_factory=dict)
    # 用户在 vMix 源列表中勾选、要上 Stream Deck 的源 key 列表
    sd_selected_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "root": self.root,
            "scan": self.scan.to_dict() if self.scan else None,
            "inputs": [i.to_dict() for i in self.inputs],
            "dynamics": [d.to_dict() for d in self.dynamics],
            "status": self.status.to_dict(),
            "synced": self.synced,
            "sd_selected_keys": self.sd_selected_keys,
        }
