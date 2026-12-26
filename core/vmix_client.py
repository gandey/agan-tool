"""vMix 客户端：生成输入定义 + 真实 AddInput 推送 + Mock 清单导出。"""
from __future__ import annotations

from pathlib import Path

from .schema import VmixInput, DynamicSource, ScanResult, MediaItem, InputType
from .status_client import send_command, get_inputs


def _write_m3u(path: Path, video_paths: list[str], loop: bool = True) -> str:
    """生成一个 m3u 播放列表文件，供 vMix VideoList 一次加载。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["#EXTM3U"]
    # #EXTINF 可选；vMix 主要解析文件行。循环由 VideoList 的 Loop 状态控制。
    for vp in video_paths:
        lines.append(vp)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def build_inputs(scan: ScanResult) -> tuple[list[VmixInput], list[DynamicSource]]:
    """根据扫描结果生成 vMix 输入定义。"""
    inputs: list[VmixInput] = []
    dynamics: list[DynamicSource] = []
    number = 1

    # 根目录：单独播放，每个素材一个源
    for item in scan.root_items:
        if item.kind == "excel":
            continue
        inputs.append(VmixInput(
            number=number, type=_input_type(item), title=item.name,
            source=item.abspath, loop=False, source_ref=item.relpath,
        ))
        number += 1

    # 子文件夹：循环组，整组作为一个 VideoList 源（通过 m3u 一次加载）
    # m3u 生成在工具自身目录，绝不在用户的项目文件夹里留下中间产物
    project_tag = Path(scan.project_root).name
    playlists_dir = Path(__file__).resolve().parent.parent / ".playlists" / project_tag
    for group in scan.loop_groups:
        videos = [i for i in group.items if i.kind == "video"]
        if not videos:
            continue
        m3u = _write_m3u(
            playlists_dir / f"{group.name}.m3u",
            [i.abspath for i in videos],
            loop=True,
        )
        inputs.append(VmixInput(
            number=number, type="VideoList", title=group.name,
            source=m3u, loop=True, group=group.name,
        ))
        number += 1

    # Excel：动态数据源
    for idx, rel in enumerate(scan.dynamic_candidates):
        # .csv 是给 Vmix 导入的数据文件（对应某个人名条源），不是工具读写的 Excel 动态源
        if rel.lower().endswith(".csv"):
            continue
        key = f"dynamic_{idx + 1}"
        inputs.append(VmixInput(
            number=number, type="Title", title=f"动态数据源 {idx + 1}",
            source=f"excel://{rel}", dynamic_key=key,
        ))
        dynamics.append(DynamicSource(
            key=key, title=f"动态数据源 {idx + 1}",
            excel_relpath=rel, vmix_input_number=number, rows=[],
        ))
        number += 1

    return inputs, dynamics


def _input_type(item: MediaItem) -> InputType:
    return {"video": "Video", "image": "Image", "audio": "AudioFile"}.get(
        item.kind, "Video"
    )  # type: ignore[return-value]


def _remove_all_inputs() -> None:
    """清空 vMix 所有输入（GUID 删除 + 延迟）。"""
    import time
    for _ in range(60):
        current = get_inputs()
        if not current:
            break
        key = current[0].get("key") or current[0]["number"]
        send_command("RemoveInput", {"Input": key})
        time.sleep(0.4)


def _delete_inputs_by_key(keys: list[str]) -> None:
    """按 key 删除输入，每个删完重新读取确认。"""
    import time
    for key in keys:
        send_command("RemoveInput", {"Input": key})
        time.sleep(0.55)


def push_to_vmix(inputs: list[VmixInput], clear_existing: bool = False) -> dict:
    """把输入定义真正推送到 vMix（AddInput）。"""
    import time
    results = []

    if clear_existing:
        # 确认式删除：每次删当前第一个，等它真的消失才继续；
        # 连续 3 次删不动（vMix 保留最后 2 个）就停止。
        stuck = 0
        for _ in range(60):
            current = get_inputs()
            if len(current) <= 2:
                break
            key = current[0].get("key") or current[0]["number"]
            before = len(current)
            send_command("RemoveInput", {"Input": key})
            time.sleep(0.7)
            after = len(get_inputs())
            if after >= before:
                stuck += 1
                if stuck >= 3:
                    break
            else:
                stuck = 0

    for i in inputs:
        if i.type == "VideoList":
            ok, resp = send_command("AddInput", {"Value": f"VideoList|{i.source}"})
            if ok:
                time.sleep(0.6)  # 等 vMix 加载完 m3u 再开循环
                # vMix 会给 VideoList 命名为 "List - 首个视频名"，无法用 i.title 匹配；
                # 直接对所有 VideoList 类型源开启循环（通常只有刚加的这一个）
                for src in get_inputs():
                    if src["type"] == "VideoList":
                        send_command("LoopOn", {"Input": src.get("key") or src["number"]})
            results.append({"number": i.number, "title": i.title, "ok": ok, "resp": resp[:120]})
        elif i.type == "Title":
            ok, resp = send_command("AddInput", {"Value": "Title|"})
            results.append({"number": i.number, "title": i.title, "ok": ok, "resp": resp[:120]})
        else:
            ok, resp = send_command("AddInput", {"Value": f"{i.type}|{i.source}"})
            results.append({"number": i.number, "title": i.title, "ok": ok, "resp": resp[:120]})

    if clear_existing:
        # 推送后，删除最前面多余的旧源，直到只剩新推的 N 个。
        # 注意：vMix 状态刷新有延迟，推送后需等待，否则读到旧状态导致不删。
        time.sleep(1.5)
        target = len(inputs)
        stuck = 0
        for _ in range(40):
            current = get_inputs()
            if len(current) <= target:
                break
            key = current[0].get("key") or current[0]["number"]
            before = len(current)
            send_command("RemoveInput", {"Input": key})
            time.sleep(0.7)
            after = len(get_inputs())
            if after >= before:
                stuck += 1
                if stuck >= 3:
                    break
            else:
                stuck = 0

    return {"pushed": len(results), "results": results}


def add_one_input(i: VmixInput) -> dict:
    """单条添加一个输入到 vMix，返回新源信息（用 key 差集精确定位）。

    逐条操作是应对 vMix 异步状态更新的关键：每次只 AddInput 一条，
    通过对比前后 key 集合找到刚加入的源，不依赖编号或标题匹配。
    """
    import time
    before = {x["key"] for x in get_inputs() if x.get("key")}

    if i.type == "VideoList":
        ok, resp = send_command("AddInput", {"Value": f"VideoList|{i.source}"})
        if ok:
            time.sleep(0.7)  # 等 vMix 解析 m3u
            for src in get_inputs():
                if src.get("key") and src["key"] not in before and src["type"] == "VideoList":
                    send_command("LoopOn", {"Input": src["key"]})
                    break
    elif i.type == "Title":
        ok, resp = send_command("AddInput", {"Value": "Title|"})
    else:
        ok, resp = send_command("AddInput", {"Value": f"{i.type}|{i.source}"})

    time.sleep(0.5)
    new = [x for x in get_inputs() if x.get("key") and x["key"] not in before]
    src = new[0] if new else None
    return {
        "ok": ok,
        "key": src["key"] if src else "",
        "number": src["number"] if src else "",
        "actual_title": src["title"] if src else "",
        "type": src["type"] if src else "",
        "resp": resp[:120],
    }


def remove_one_source(key: str) -> dict:
    """按 key 删除 vMix 中的单个源（key 是 GUID，比编号可靠）。"""
    import time
    ok, resp = send_command("RemoveInput", {"Input": key})
    time.sleep(0.6)
    return {"ok": ok, "resp": resp[:120]}


def set_title_text(input_number: int, text: str, field: str = "Headline") -> tuple[bool, str]:
    """设置人名条 title 源的文本（vMix SetText）。"""
    return send_command("SetText", {
        "Input": str(input_number),
        "SelectedName": field,
        "Value": text,
    })


def to_import_manifest(inputs: list[VmixInput]) -> dict:
    """导出可导入清单（Mock 模式）。"""
    return {
        "mode": "mock",
        "api_endpoint": "http://127.0.0.1:8088/api/",
        "inputs": [i.to_dict() for i in inputs],
        "commands": [
            {"function": "AddInput", "params": {"Value": f"{i.type}|{i.source}"}}
            for i in inputs
        ],
    }
