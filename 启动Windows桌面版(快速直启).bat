@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo 首次运行，正在自动初始化虚拟环境与依赖...
    call "%~dp0setup_env.bat" --no-pause
    if errorlevel 1 exit /b 1
)

start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0demo\desktop_app.py"
