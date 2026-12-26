"""Desktop shortcut entry: ensure Agan's Tool service is online and open dashboard."""
import ctypes
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765"
HEALTH = URL + "/api/health"


def alive() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def main():
    if not alive():
        subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", "8765"],
            cwd=str(ROOT),
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        for _ in range(40):  # wait up to 20 seconds
            if alive():
                break
            time.sleep(0.5)
    if alive():
        webbrowser.open(URL)
    else:
        ctypes.windll.user32.MessageBoxW(
            0, "Agan's Tool 服务启动失败，请检查端口 8765 是否被占用。", "Agan's Tool", 0x10
        )


if __name__ == "__main__":
    main()
