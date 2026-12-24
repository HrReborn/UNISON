@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo 首次运行，正在自动初始化虚拟环境与依赖...
    call "%~dp0setup_env.bat" --no-pause
    if errorlevel 1 exit /b 1
)

echo ========================================================
echo   正在启动 CAD PDF 零件提取与自动排版工作台 (Web 开发热重载模式)...
echo   访问地址: http://127.0.0.1:8765
echo ========================================================
cd /d "%~dp0demo"
start "" "http://127.0.0.1:8765"
"%~dp0.venv\Scripts\python.exe" -m uvicorn app:app --host 127.0.0.1 --port 8765 --reload
pause
