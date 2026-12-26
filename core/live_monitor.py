"""vMix 直播监控（只读）。

全部数据来源均为只读，不会改动 vMix 设置、不重启 vMix、不影响推流：
1. vMix Web API        http://127.0.0.1:8088/api      状态 / 输入 / 转场 / 音频 / 动态源
2. 推流编码日志         C:\\ProgramData\\vMix\\streaming\\streaming*.log（ffmpeg -report）
3. 当前设置备份         C:\\ProgramData\\vMix\\settingbackups\\current.config
4. 当前预设 .vmix       Web API 的 <preset> 指向（仅取 SelectedIndex / OutputFormat）
5. 服务日志             C:\\ProgramData\\vMix\\service.log（vMix 进程号、重启检测）
6. 本机性能计数器       CPU / 内存 / 网卡（ctypes 直读）、GPU（nvml.dll 进程内直读）、vMix 进程
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import html as _html
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET

from pathlib import Path

VMIX_API = "http://127.0.0.1:8088/api"
PROGRAM_DATA = Path(r"C:\ProgramData\vMix")
CONFIG_PATH = PROGRAM_DATA / "settingbackups" / "current.config"
SERVICE_LOG = PROGRAM_DATA / "service.log"
STREAM_DIR = PROGRAM_DATA / "streaming"


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _num(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _fps_from_raw(raw):
    """vMix 的 FrameRate 多为「每帧 100ns 数」（333333 → 30fps），也兼容直接写 30。"""
    n = _num(raw, 0)
    if n <= 0:
        return 0.0
    return round(10_000_000 / n, 2) if n > 260 else round(n, 2)


def _mask_url(url):
    """推流地址脱敏：只保留 协议://主机，路径/密钥一律打码。"""
    url = (url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    host, _, path = rest.partition("/")
    if not path:
        return url
    return f"{scheme}://{host}/••••"


def _basename(p):
    p = (p or "").strip()
    return re.split(r"[\\/]", p)[-1] if p else ""


def _fmt_dur(sec):
    sec = int(max(0, _num(sec, 0)))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def _xml_fragment(raw):
    """把一段被转义过的 XML 文本解析成 <r> 根节点（多顶层标签也可）。"""
    s = _html.unescape(raw or "").strip()
    if not s:
        return None
    try:
        return ET.fromstring("<r>" + s + "</r>")
    except Exception:
        return None


def _label(size, fps, interlaced=False):
    """'1920x1080' + 30 → '1080p30'；3840x2160 + 30 → '4K30'。"""
    m = re.match(r"\s*(\d+)\s*[xX×]\s*(\d+)", size or "")
    w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    f = int(round(fps)) if fps else 0
    names = {2160: "4K", 1440: "1440p", 1080: "1080p", 720: "720p", 576: "576p", 480: "480p"}
    if not h:
        return "—"
    base = names.get(h, f"{w}×{h}")
    lab = f"{base}{f}" if f else base
    if interlaced:
        lab += "i"
    return lab


# ---------------------------------------------------------------------------
# 1) vMix Web API 状态 XML
# ---------------------------------------------------------------------------
def _fetch_vmix_xml():
    try:
        req = urllib.request.Request(VMIX_API, headers={"Connection": "close"})
        with urllib.request.urlopen(req, timeout=1.5) as r:
            raw = r.read().decode("utf-8", "replace")
        if "<vmix" not in raw:
            return None
        return ET.fromstring(raw)
    except Exception:
        return None


def _parse_vmix(root):
    def t(tag):
        el = root.find(tag)
        return (el.text or "").strip() if el is not None else ""

    flags = {
        k: t(k).lower() == "true"
        for k in ("fadeToBlack", "recording", "external", "streaming", "playList", "multiCorder", "fullscreen")
    }

    inputs = []
    for el in root.findall("./inputs/input"):
        it = {
            "number": int(_num(el.get("number"), 0)),
            "key": el.get("key", ""),
            "type": el.get("type", ""),
            "title": el.get("title", ""),
            "state": el.get("state", ""),
            "loop": el.get("loop") == "True",
            "muted": el.get("muted") == "True",
            "solo": el.get("solo") == "True",
            "volume": int(_num(el.get("volume"), 0)),
            "balance": int(_num(el.get("balance"), 0)),
            "gain_db": round(_num(el.get("gainDb"), 0), 1),
            "audiobusses": el.get("audiobusses", ""),
            "position_ms": int(_num(el.get("position"), 0)),
            "duration_ms": int(_num(el.get("duration"), 0)),
            "meter1": round(_num(el.get("meterF1"), 0), 1),
            "meter2": round(_num(el.get("meterF2"), 0), 1),
            "selected_index": el.get("selectedIndex"),
            "overlay_index": None,
            "overlay_base": None,
            "texts": [
                {"index": int(_num(tx.get("index"), 0)), "name": tx.get("name", ""), "value": (tx.text or "").strip()}
                for tx in el.findall("text") if tx.get("name")
            ],
            "items": [
                {"name": _basename((item.text or "").strip()), "selected": item.get("selected") == "true"}
                for item in el.findall("./list/item")
            ],
        }
        ov = el.find("overlay")
        if ov is not None:
            it["overlay_index"] = int(_num(ov.get("index"), 0)) or None
            it["overlay_base"] = ov.get("key", "")
        inputs.append(it)

    by_key = {i["key"]: i for i in inputs}
    for i in inputs:
        if i["overlay_base"]:
            base = by_key.get(i["overlay_base"])
            i["overlay_base"] = base["title"] if base else ""

    overlays = []
    for n in range(1, 9):
        occ = next((i for i in inputs if i["overlay_index"] == n), None)
        overlays.append({
            "index": n,
            "on": occ is not None,
            "title": occ["title"] if occ else "",
            "input": occ["number"] if occ else None,
            "base": occ["overlay_base"] if occ else "",
        })

    transitions = [
        {
            "number": int(_num(e.get("number"), 0)),
            "effect": e.get("effect", ""),
            "duration": int(_num(e.get("duration"), 0)),
        }
        for e in root.findall("./transitions/transition")
    ]

    audio = {}
    for tag, label in (("master", "master"), ("busA", "busA"), ("busB", "busB")):
        el = root.find("./audio/" + tag)
        if el is not None:
            audio[label] = {
                "volume": int(_num(el.get("volume"), 0)),
                "muted": el.get("muted") == "True",
                "meter1": round(_num(el.get("meterF1"), 0), 1),
                "meter2": round(_num(el.get("meterF2"), 0), 1),
                "headphones": int(_num(el.get("headphonesVolume"), 0)) if tag == "master" else None,
            }

    dynamic = {}
    dyn_el = root.find("dynamic")
    if dyn_el is not None:
        for ch in dyn_el:
            dynamic[ch.tag] = (ch.text or "").strip()

    preset = t("preset")
    return {
        "version": t("version"),
        "edition": t("edition"),
        "preset": preset,
        "preset_name": _basename(preset),
        "preview": int(_num(t("preview"), 0)),
        "active": int(_num(t("active"), 0)),
        "flags": flags,
        "transitions": transitions,
        "overlays": overlays,
        "inputs": inputs,
        "audio": audio,
        "dynamic": dynamic,
    }


# ---------------------------------------------------------------------------
# 2) vMix 设置备份 current.config / 当前预设 .vmix
# ---------------------------------------------------------------------------
_cfg_cache = {"key": None, "data": None}
_preset_cache = {"key": None, "data": None}


def _parse_destination(el):
    if el is None:
        return None
    if len(list(el)) == 0 and (el.text or "").strip():
        # 兼容整段被转义的写法
        x = _xml_fragment(el.text)
        if x is None:
            return None
        el = x

    def g(tag):
        e = el.find(tag)
        return (e.text or "").strip() if e is not None else ""

    url = g("URL")
    stream = g("Stream")
    provider = g("Provider")
    if not url and not stream and not provider:
        return None
    scheme = url.split("://", 1)[0].upper() if "://" in url else ""
    return {
        "provider": (provider or scheme or "自定义").replace("_", " "),
        "url": _mask_url(url) or "—",
        "key_set": bool(stream or g("Password")),
    }


def _parse_stream_slots(el):
    """current.config → FMLESettings（3 档推流设置的 ArrayOfString）。"""
    slots = []
    if el is None:
        return slots
    for s_el in el.findall(".//string"):
        raw = (s_el.text or "").strip()
        if not raw:
            continue
        x = _xml_fragment(raw)
        if x is None:
            continue

        def g(tag):
            e = x.find(tag)
            return (e.text or "").strip() if e is not None else ""

        dests = []
        dmap = {}
        for child in x:
            if child.tag.startswith("Destination"):
                d = _parse_destination(child)
                if d:
                    dmap[child.tag] = d
        for k in sorted(dmap, key=lambda s: int(re.sub(r"\D", "", s) or 0)):
            dests.append(dmap[k])
        slots.append({
            "index": len(slots) + 1,
            "width": int(_num(g("EncodeWidth"), 0)),
            "height": int(_num(g("EncodeHeight"), 0)),
            "fps": _fps_from_raw(g("FrameRate")) or None,
            "bitrate_kbps": int(_num(g("VideoDataRate"), 0)) or None,
            "keyframe": g("KeyframeFrequency"),
            "profile": g("Profile"),
            "level": g("Level"),
            "preset": g("Preset"),
            "hardware": g("HardwareEncoding") == "1",
            "audio_format": g("AudioFormat"),
            "audio_kbps": int(_num(g("AudioDataRate0"), 0)) or None,
            "delay": int(_num(g("StreamDelay"), 0)),
            "destinations": dests,
        })
    return slots


def _parse_recording(raw):
    x = _xml_fragment(raw)
    if x is None:
        return None

    def g(tag):
        e = x.find(tag)
        return (e.text or "").strip() if e is not None else ""

    return {
        "size": g("Size"),
        "fps": _fps_from_raw(g("FrameRate")) or None,
        "filename": _basename(g("Filename")),
    }


def _load_config():
    try:
        st = CONFIG_PATH.stat()
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _cfg_cache["key"] == key:
        return _cfg_cache["data"]
    try:
        root = ET.parse(CONFIG_PATH).getroot()
        settings = {}
        for st_el in root.iter("setting"):
            name = st_el.get("name")
            if not name:
                continue
            v = st_el.find("value")
            if v is None:
                continue
            if (st_el.get("serializeAs") or "").lower() == "xml":
                settings[name] = v
            else:
                settings[name] = (v.text or "").strip()

        def s(k):
            v = settings.get(k, "")
            return v if isinstance(v, str) else ""

        out = {
            "output_size": s("OutputSize"),
            "fps_raw": s("FrameRate"),
            "fps": _fps_from_raw(s("FrameRate")),
            "interlaced": s("FrameRateInterlaced").lower() == "true",
            "virtual_size": s("VirtualSize"),
            "virtual_fps": _fps_from_raw(s("VirtualFrameRate")),
            "ndi_output": s("NDIOutputExternal").lower() == "true",
            "stream_slots": _parse_stream_slots(settings.get("FMLESettings")),
            "recording": _parse_recording(settings.get("RecordingSettings")),
            "mtime": round(st.st_mtime, 1),
        }
    except Exception:
        return None
    _cfg_cache["key"] = key
    _cfg_cache["data"] = out
    return out


def _load_preset(path_str):
    if not path_str:
        return None
    p = Path(path_str)
    try:
        st = p.stat()
    except OSError:
        return None
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _preset_cache["key"] == key:
        return _preset_cache["data"]
    try:
        root = ET.parse(p).getroot()
        data = {"selected": 0, "output_size": "", "output_fps": 0.0}
        ss = root.find(".//StreamingSettings")
        if ss is not None:
            data["selected"] = int(_num(ss.get("SelectedIndex"), 0))
        of = root.find(".//OutputFormat")
        if of is not None:
            data["output_size"] = of.get("OutputSize", "")
            data["output_fps"] = _fps_from_raw(of.get("OutputFrameRate", ""))
    except Exception:
        return None
    _preset_cache["key"] = key
    _preset_cache["data"] = data
    return data


# ---------------------------------------------------------------------------
# 3) 推流编码日志（ffmpeg -report，实时追加）
# ---------------------------------------------------------------------------
_PROGRESS_RE = re.compile(
    r"frame=\s*(\d+)\s+fps=\s*([\d.]+)\s+q=\s*(-?[\d.]+)\s+size=\s*(\S+)\s+"
    r"time=\s*(\d+):(\d+):(\d+(?:\.\d+)?)\s+bitrate=\s*(\S+)\s+speed=\s*([\d.]+)x"
)
_FPS_IN_RE = re.compile(r"Stream #0:0: Video:.*?,\s*(\d+(?:\.\d+)?)\s*fps")
_WARN_RES = [
    (r"past duration .*? too large", "Past duration too large"),
    (r"non-monotonous dts", "Non-monotonous DTS"),
    (r"connection (?:refused|reset|timed out)|broken pipe", "连接中断 / 超时"),
    (r"application provided invalid", "时间戳非法"),
    (r"\bfailed\b|\bfailure\b", "ffmpeg 报错"),
    (r"\berror\b", "ffmpeg 报错"),
]

_log_cache = {"key": None, "data": None}


def _win_split(cmd):
    return [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', cmd or "")]


def _parse_command(cmd):
    toks = _win_split(cmd)

    def first(*names):
        for n in names:
            if n in toks:
                i = toks.index(n)
                if i + 1 < len(toks):
                    return toks[i + 1]
        return ""

    def last(*names):
        for n in names:
            idx = [i for i, t in enumerate(toks) if t == n]
            if idx and idx[-1] + 1 < len(toks):
                return toks[idx[-1] + 1]
        return ""

    # ffmpeg -report 的命令行里路径是二次转义的（C:\\Users\\...），显示前还原
    target = (toks[-1] if toks else "").replace("\\\\", "\\")
    out = {
        "video_codec": first("-codec:v", "-c:v", "-vcodec"),
        "size": first("-s:v", "-s"),
        "video_bitrate": first("-b:v", "-b"),
        "maxrate": first("-maxrate:v", "-maxrate"),
        "bufsize": first("-bufsize:v", "-bufsize"),
        "gop": first("-g:v", "-g"),
        "preset": first("-preset:v", "-preset"),
        "profile": first("-profile:v", "-profile"),
        "pix_fmt": first("-pix_fmt:v", "-pix_fmt"),
        "audio_codec": first("-codec:a", "-c:a", "-acodec"),
        "audio_bitrate": first("-b:a"),
        "format": last("-f"),
        "target": target,
        "target_display": _mask_url(target) if "://" in target else target,
    }
    return out


def _analyze_log(p: Path):
    st = p.stat()
    now = time.time()
    with p.open("rb") as f:
        head = f.read(16384).decode("utf-8", "replace")
        size = st.st_size
        tail_len = min(size, 2_000_000)
        f.seek(size - tail_len)
        tail = f.read().decode("utf-8", "replace")

    started = ""
    m = re.search(r"ffmpeg started on (\d{4}-\d{2}-\d{2}) at (\d{2}:\d{2}:\d{2})", head)
    if m:
        started = f"{m.group(1)} {m.group(2)}"

    cmd = ""
    i = head.find("Command line:")
    if i >= 0:
        rest = head[i + len("Command line:"):].lstrip("\r\n ")
        cmd = rest.splitlines()[0].strip() if rest else ""
    cmd_info = _parse_command(cmd)

    target_fps = 0.0
    fm = _FPS_IN_RE.search(head) or _FPS_IN_RE.search(tail)
    if fm:
        target_fps = _num(fm.group(1), 0)
    if not target_fps and cmd_info.get("size"):
        pass
    cmd_info["fps"] = target_fps or None
    if not cmd_info.get("gop_sec") and cmd_info.get("gop") and target_fps:
        g = _num(cmd_info["gop"], 0)
        if g > 0:
            cmd_info["gop_sec"] = round(g / target_fps, 2)

    matches = _PROGRESS_RE.findall(tail)
    progress = None
    stats = {}
    if matches:
        last = matches[-1]
        frames = int(last[0])
        fps = float(last[1])
        q = float(last[2])
        size_s = last[3]
        t_sec = int(last[4]) * 3600 + int(last[5]) * 60 + float(last[6])
        bitrate_s = last[7]
        speed = float(last[8])
        progress = {
            "frames": frames, "fps": round(fps, 1), "q": round(q, 1), "size": size_s,
            "time_s": round(t_sec, 2), "bitrate": bitrate_s, "speed": round(speed, 3),
        }
        steady = [
            r for r in matches
            if (int(r[4]) * 3600 + int(r[5]) * 60 + float(r[6])) >= 5
        ] or matches
        min_fps = min(float(r[1]) for r in steady)
        min_speed = min(float(r[8]) for r in steady)
        stats = {
            "records": len(steady),
            "min_fps": round(min_fps, 1),
            "min_speed": round(min_speed, 3),
            "low_fps_records": sum(1 for r in steady if target_fps and float(r[1]) < target_fps * 0.95),
            "low_speed_records": sum(1 for r in steady if float(r[8]) < 0.95),
            "drop_est": 0, "drop_pct": 0.0,
        }
        if target_fps:
            expected = round(t_sec * target_fps)
            drop = max(0, expected - frames)
            stats["drop_est"] = int(drop)
            stats["drop_pct"] = round(100.0 * drop / expected, 2) if expected else 0.0

    low = tail.lower()
    warnings = []
    for pat, label in _WARN_RES:
        cnt = len(re.findall(pat, low))
        if cnt:
            warnings.append({"label": label, "count": cnt})

    ended = bool(re.search(r"video:\s*\d+\s*kB", tail)) or ("lsize=" in low)
    totals = None
    tm = re.search(r"video:\s*(\d+)\s*kB\s+audio:\s*(\d+)\s*kB", tail)
    if tm:
        totals = {"video_kb": int(tm.group(1)), "audio_kb": int(tm.group(2))}

    return {
        "available": True,
        "name": p.name,
        "mtime": round(st.st_mtime, 1),
        "age_s": round(max(0.0, now - st.st_mtime), 1),
        "started": started,
        "ended": ended,
        "warnings": warnings,
        "command": cmd_info,
        "progress": progress,
        "stats": stats,
        "totals": totals,
    }


def _latest_stream():
    try:
        files = [f for f in STREAM_DIR.glob("streaming*.log") if f.is_file()]
    except OSError:
        files = []
    if not files:
        return {"available": False}
    p = max(files, key=lambda f: f.stat().st_mtime)
    try:
        st = p.stat()
    except OSError:
        return {"available": False}
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _log_cache["key"] == key and _log_cache["data"] is not None:
        cached = dict(_log_cache["data"])
        cached["age_s"] = round(max(0.0, time.time() - st.st_mtime), 1)
        return cached
    try:
        data = _analyze_log(p)
    except Exception as e:  # 日志异常绝不拖垮监控接口
        return {"available": False, "error": str(e)[:120]}
    _log_cache["key"] = key
    _log_cache["data"] = data
    return dict(data)


# ---------------------------------------------------------------------------
# 4) 本机性能：CPU / 内存 / 网卡（ctypes）、GPU（nvidia-smi 后台线程）、vMix 进程
# ---------------------------------------------------------------------------
class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.DWORD)]


def _ft(ft):
    return (ft.hi << 32) | ft.lo


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _MIB_IFROW(ctypes.Structure):
    _fields_ = [
        ("wszName", wt.WCHAR * 256), ("dwIndex", wt.DWORD), ("dwType", wt.DWORD), ("dwMtu", wt.DWORD),
        ("dwSpeed", wt.DWORD), ("dwPhysAddrLen", wt.DWORD), ("bPhysAddr", ctypes.c_ubyte * 8),
        ("dwAdminStatus", wt.DWORD), ("dwOperStatus", wt.DWORD), ("dwLastChange", wt.DWORD),
        ("dwInOctets", wt.DWORD), ("dwInUcastPkts", wt.DWORD), ("dwInNUcastPkts", wt.DWORD),
        ("dwInDiscards", wt.DWORD), ("dwInErrors", wt.DWORD), ("dwInUnknownProtos", wt.DWORD),
        ("dwOutOctets", wt.DWORD), ("dwOutUcastPkts", wt.DWORD), ("dwOutNUcastPkts", wt.DWORD),
        ("dwOutDiscards", wt.DWORD), ("dwOutErrors", wt.DWORD), ("dwOutQLen", wt.DWORD),
        ("dwDescrLen", wt.DWORD), ("bDescr", ctypes.c_ubyte * 256),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_sys_lock = threading.Lock()
_sys_state = {"cpu_prev": None, "net_prev": None, "proc_prev": None, "cpu": None, "net": None}
_pid_cache = {"key": None, "pid": None}


def _sample_cpu():
    idle, ker, usr = _FILETIME(), _FILETIME(), _FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(ker), ctypes.byref(usr)):
        return _sys_state["cpu"]
    cur = (_ft(idle), _ft(ker), _ft(usr))
    now = time.monotonic()
    prev = _sys_state["cpu_prev"]
    _sys_state["cpu_prev"] = (cur, now)
    if prev is None:
        return _sys_state["cpu"]
    (pi, pk, pu), pt = prev
    total = (cur[1] - pk) + (cur[2] - pu)
    if total <= 0 or now <= pt:
        return _sys_state["cpu"]
    val = round(max(0.0, min(100.0, (total - (cur[0] - pi)) * 100.0 / total)), 1)
    _sys_state["cpu"] = val
    return val


def _mem():
    try:
        m = _MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        total = m.ullTotalPhys / 1073741824.0
        used = (m.ullTotalPhys - m.ullAvailPhys) / 1073741824.0
        return {
            "percent": round(used * 100.0 / total, 1) if total else 0.0,
            "used_gb": round(used, 1), "total_gb": round(total, 1),
        }
    except Exception:
        return None


def _if_counters():
    try:
        size = wt.DWORD(0)
        buf = ctypes.create_string_buffer(65536)
        iphlp = ctypes.windll.iphlpapi
        ret = iphlp.GetIfTable(buf, ctypes.byref(size), False)
        if ret == 122:  # ERROR_INSUFFICIENT_BUFFER
            buf = ctypes.create_string_buffer(max(size.value, 65536))
            ret = iphlp.GetIfTable(buf, ctypes.byref(size), False)
        if ret != 0:
            return None
        n = ctypes.c_uint32.from_buffer_copy(buf.raw[:4]).value
        sz = ctypes.sizeof(_MIB_IFROW)
        inn = out = 0
        for i in range(n):
            off = 4 + i * sz
            row = _MIB_IFROW.from_buffer_copy(buf.raw[off:off + sz])
            # 仅统计已启用的以太网 / Wi-Fi 物理网卡
            if row.dwOperStatus == 1 and row.dwType in (6, 71):
                inn += row.dwInOctets
                out += row.dwOutOctets
        return inn, out
    except Exception:
        return None


def _sample_net():
    cur = _if_counters()
    if cur is None:
        return _sys_state["net"]
    now = time.monotonic()
    prev = _sys_state["net_prev"]
    _sys_state["net_prev"] = (cur, now)
    if prev is None:
        return _sys_state["net"]
    (pin, pout), pt = prev
    dt = now - pt
    if dt <= 0:
        return _sys_state["net"]
    d_in = (cur[0] - pin) & 0xFFFFFFFF
    d_out = (cur[1] - pout) & 0xFFFFFFFF
    val = {
        "up_mbps": round(d_out * 8.0 / dt / 1e6, 2),
        "down_mbps": round(d_in * 8.0 / dt / 1e6, 2),
    }
    _sys_state["net"] = val
    return val


def _proc_stats(pid):
    if not pid:
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wt.HANDLE
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid))
    if not h:
        return None
    try:
        c, e, k, u = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        ok = k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u))
        ticks = (_ft(k) + _ft(u)) if ok else 0
        pmc = _PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
        ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
        mem_mb = pmc.WorkingSetSize / 1048576.0
    except Exception:
        return None
    finally:
        k32.CloseHandle(h)
    now = time.monotonic()
    prev = _sys_state["proc_prev"]
    cpu = None
    if prev and prev[0] == int(pid):
        dticks = ticks - prev[1]
        dt = now - prev[2]
        if dt > 0 and dticks >= 0:
            cpu = round(dticks / 1e7 / dt * 100.0, 1)
    _sys_state["proc_prev"] = (int(pid), ticks, now)
    return {"pid": int(pid), "mem_mb": int(mem_mb), "cpu": cpu}


def _vmix_pid():
    try:
        st = SERVICE_LOG.stat()
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _pid_cache["key"] == key:
        return _pid_cache["pid"]
    try:
        with SERVICE_LOG.open("rb") as f:
            f.seek(max(0, st.st_size - 262144))
            txt = f.read().decode("utf-8", "replace")
        m = re.findall(r"PROCESS:\s*(\d+)", txt)
        pid = int(m[-1]) if m else None
    except Exception:
        pid = None
    _pid_cache["key"] = key
    _pid_cache["pid"] = pid
    return pid


class _NVML_UTIL(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NVML_MEM(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _GpuReader:
    """进程内直接调用 NVML（nvml.dll）读 GPU 利用率 / 显存 / 温度。

    比反复启动 nvidia-smi 子进程快得多，也避免在服务进程里子进程偶发失败。
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.dll = None
        self.handle = None
        self.name = ""
        self.err = ""
        self.tried = 0.0
        self.inited = False

    def _init(self):
        self.tried = time.time()
        try:
            try:
                n = ctypes.WinDLL("nvml.dll")
            except OSError:
                n = ctypes.WinDLL(r"C:\Windows\System32\nvml.dll")
            rc = n.nvmlInit_v2()
            if rc != 0:
                raise RuntimeError(f"nvmlInit_v2 rc={rc}")
            cnt = ctypes.c_uint()
            if n.nvmlDeviceGetCount_v2(ctypes.byref(cnt)) != 0 or cnt.value < 1:
                raise RuntimeError("no NVIDIA GPU")
            h = ctypes.c_void_p()
            if n.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) != 0:
                raise RuntimeError("nvmlDeviceGetHandleByIndex_v2 failed")
            buf = ctypes.create_string_buffer(128)
            name = ""
            if n.nvmlDeviceGetName(h, buf, 128) == 0:
                name = buf.value.decode("utf-8", "replace")
            self.dll, self.handle, self.name = n, h, name
            self.inited = True
            self.err = ""
        except Exception as e:
            self.inited = False
            self.err = f"{type(e).__name__}: {e}"

    def sample(self):
        with self.lock:
            if not self.inited:
                if time.time() - self.tried < 30:
                    return {"ok": False, "err": self.err or "NVML 未就绪"}
                self._init()
                if not self.inited:
                    return {"ok": False, "err": self.err}
            try:
                u = _NVML_UTIL()
                if self.dll.nvmlDeviceGetUtilizationRates(self.handle, ctypes.byref(u)) != 0:
                    return {"ok": False, "err": "util rc"}
                m = _NVML_MEM()
                self.dll.nvmlDeviceGetMemoryInfo(self.handle, ctypes.byref(m))
                t = ctypes.c_uint()
                self.dll.nvmlDeviceGetTemperature(self.handle, 0, ctypes.byref(t))
                return {
                    "ok": True, "name": self.name, "util": int(u.gpu),
                    "mem_used": int(m.used // 1048576), "mem_total": int(m.total // 1048576),
                    "temp": int(t.value),
                }
            except Exception as e:
                return {"ok": False, "err": f"{type(e).__name__}: {e}"}


_gpu = _GpuReader()


def _system_snapshot(pid):
    with _sys_lock:
        cpu = _sample_cpu()
        net = _sample_net()
        proc = _proc_stats(pid) if pid else None
    return {"cpu": cpu, "mem": _mem(), "gpu": _gpu.sample(), "net": net, "vmix_proc": proc}


# ---------------------------------------------------------------------------
# 5) 告警状态机（事件流 + 活跃告警）
# ---------------------------------------------------------------------------
_LEVEL_ORDER = {"crit": 0, "warn": 1, "info": 2}
_ACTIVE_KEYS = ("vmix_off", "fps", "speed", "drop", "stale")


class _Signal:
    def __init__(self):
        self.lock = threading.Lock()
        self.seq = 0
        self.events = []          # 最新在前，最多 80 条
        self.active = {}          # key -> {key, level, text}
        self.prev = {}
        self.seen = {}            # key -> 上次推送时间（同类 60 秒节流）
        self.ready = False
        self.stream_since = None

    def push(self, level, key, text):
        now = time.time()
        last = self.seen.get(key)
        if last is not None and now - last < 60:
            return
        self.seen[key] = now
        self.seq += 1
        self.events.insert(0, {
            "seq": self.seq, "ts": round(now, 1),
            "time": time.strftime("%H:%M:%S", time.localtime(now)),
            "level": level, "key": key, "text": text,
        })
        del self.events[80:]

    def set_active(self, key, level, text):
        cur = self.active.get(key)
        if cur is None:
            self.active[key] = {"key": key, "level": level, "text": text}
            self.push(level, key, text)
        elif cur["level"] != level:
            self.active[key] = {"key": key, "level": level, "text": text}
            if level == "crit":
                self.push(level, key, text)
        else:
            cur["text"] = text


_signal = _Signal()


def _evaluate(sig, online, vmix, stream, pid):
    flags = vmix["flags"] if vmix else {}
    streaming = bool(flags.get("streaming"))
    cmd = stream.get("command") or {}
    prog = stream.get("progress") or {}
    with sig.lock:
        first = not sig.ready
        if first:
            sig.ready = True
        prev = dict(sig.prev) if not first else {"online": online, "streaming": streaming, "pid": pid}

        if streaming and not prev.get("streaming"):
            sig.stream_since = time.time()
        elif not streaming:
            sig.stream_since = None

        desired = {}
        if not online:
            desired["vmix_off"] = ("crit", "与 vMix 的连接中断（127.0.0.1:8088 无响应）")
        else:
            if not first:
                if not prev.get("online", True):
                    sig.push("info", "vmix_on", f"vMix 已恢复连接（v{vmix.get('version', '')}）")
                if pid and prev.get("pid") and int(prev["pid"]) != int(pid):
                    sig.push("warn", "vmix_restart", f"检测到 vMix 已重启（进程 {prev['pid']} → {pid}）")
                if streaming and not prev.get("streaming"):
                    desc = " · " + " ".join(
                        x for x in (cmd.get("size"), cmd.get("video_bitrate"), cmd.get("video_codec")) if x
                    )
                    sig.push("info", "stream_start", "推流已开始" + (desc if desc.strip(" ·") else ""))
                elif not streaming and prev.get("streaming"):
                    warnings = stream.get("warnings") or []
                    if stream.get("ended") and not warnings:
                        t = _num(prog.get("time_s"), 0)
                        sig.push("info", "stream_stop", f"推流已结束 · 时长 {_fmt_dur(t)} · 无异常")
                    elif warnings:
                        sig.push("crit", "stream_abort", "推流异常中断：" + warnings[0]["label"])
                    elif stream.get("available") and not stream.get("ended"):
                        sig.push("warn", "stream_stop", "推流已停止（编码日志未出现正常结束标记）")
                    else:
                        sig.push("info", "stream_stop", "推流已停止")

            if streaming:
                if stream.get("is_live") and prog:
                    target = _num(cmd.get("fps"), 0)
                    fps = _num(prog.get("fps"), 0)
                    speed = _num(prog.get("speed"), 1.0)
                    if target and fps and fps < target * 0.95:
                        lvl = "crit" if fps < target * 0.85 else "warn"
                        desired["fps"] = (lvl, f"编码帧率偏低：{fps:.1f} / {target:.0f} fps")
                    if speed < 0.95:
                        lvl = "crit" if speed < 0.85 else "warn"
                        desired["speed"] = (lvl, f"编码速度跟不上：{speed:.2f}x（低于 0.95x 会掉帧）")
                    st = stream.get("stats") or {}
                    drop = _num(st.get("drop_est"), 0)
                    pct = _num(st.get("drop_pct"), 0)
                    if target and drop >= max(2.0, target * 0.5):
                        lvl = "crit" if pct >= 5 else "warn"
                        desired["drop"] = (lvl, f"掉帧估算 {int(drop)} 帧（{pct:.1f}%，按已播时长 × 设定帧率对比）")
                else:
                    age = _num(stream.get("age_s"), 0)
                    since = sig.stream_since or time.time()
                    if stream.get("available") and not stream.get("ended") and age > 10:
                        desired["stale"] = ("warn", f"推流已开启，但编码日志已 {int(age)} 秒未更新")
                    elif time.time() - since > 15:
                        desired["stale"] = ("warn", "推流已开启超过 15 秒，但未发现实时编码日志")

        for key, (lvl, text) in desired.items():
            sig.set_active(key, lvl, text)
        for key in [k for k in list(sig.active) if k in _ACTIVE_KEYS and k not in desired]:
            sig.active.pop(key, None)

        sig.prev = {"online": online, "streaming": streaming, "pid": pid}


# ---------------------------------------------------------------------------
# 6) 汇总输出
# ---------------------------------------------------------------------------
def _build_output(cfg, preset):
    out = {
        "size": "—", "fps": 0.0, "interlaced": False, "label": "—",
        "virtual_size": "", "virtual_fps": 0.0, "ndi_output": False,
        "recording": None,
        "stream": {"selected": 0, "slots": []},
        "config_mtime": None,
    }
    if cfg:
        out.update({
            "size": cfg.get("output_size") or "—",
            "fps": cfg.get("fps") or 0.0,
            "interlaced": bool(cfg.get("interlaced")),
            "virtual_size": cfg.get("virtual_size") or "",
            "virtual_fps": cfg.get("virtual_fps") or 0.0,
            "ndi_output": bool(cfg.get("ndi_output")),
            "recording": cfg.get("recording"),
            "config_mtime": cfg.get("mtime"),
        })
        slots = cfg.get("stream_slots") or []
        sel = 0
        if preset and preset.get("selected") is not None:
            sel = int(preset["selected"])
        sel = max(0, min(sel, max(0, len(slots) - 1))) if slots else 0
        out["stream"] = {"selected": sel, "slots": slots}
    elif preset:
        out["size"] = preset.get("output_size") or "—"
        out["fps"] = preset.get("output_fps") or 0.0
    out["label"] = _label(out["size"], out["fps"], out["interlaced"])
    if out["virtual_size"]:
        out["virtual_label"] = _label(out["virtual_size"], out["virtual_fps"])
    else:
        out["virtual_label"] = ""
    return out


def snapshot():
    """返回一次完整的只读监控快照（供 /api/monitor 使用）。"""
    now = time.time()
    root = _fetch_vmix_xml()
    vmix = _parse_vmix(root) if root is not None else None
    connected = vmix is not None

    cfg = _load_config()
    preset = _load_preset(vmix["preset"] if vmix else "")
    output = _build_output(cfg, preset)

    stream = _latest_stream()
    streaming = bool(vmix and vmix["flags"]["streaming"])
    stream["is_live"] = bool(
        stream.get("available") and streaming and not stream.get("ended") and _num(stream.get("age_s"), 999) <= 10
    )

    pid = _vmix_pid()
    system = _system_snapshot(pid)

    _evaluate(_signal, connected, vmix, stream, pid)

    with _signal.lock:
        active = sorted(_signal.active.values(), key=lambda a: _LEVEL_ORDER.get(a["level"], 9))
        events = list(_signal.events[:40])

    return {
        "ts": round(now, 1),
        "time": time.strftime("%H:%M:%S", time.localtime(now)),
        "connected": connected,
        "vmix": vmix,
        "output": output,
        "stream": stream,
        "system": system,
        "active_alerts": active,
        "alerts": events,
    }
