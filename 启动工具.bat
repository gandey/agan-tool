@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 Agan's Tool...
echo 启动后请在浏览器打开：http://127.0.0.1:8765
echo 关闭本窗口即停止服务
where python >nul 2>nul
if errorlevel 1 (
  echo 未检测到 Python，请先安装 Python 3 并勾选 Add to PATH。
  pause
  exit /b 1
)
python -m uvicorn app:app --host 127.0.0.1 --port 8765
pause
