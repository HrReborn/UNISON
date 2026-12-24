@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   [1/3] 检查 Python 环境 (需 Python 3.10+)...
echo ========================================================
where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10 - 3.13 并勾选 "Add Python to PATH"。
    pause
    exit /b 1
)
python --version

if not exist ".venv\Scripts\python.exe" (
    echo ========================================================
    echo   [2/3] 正在创建本地虚拟环境 .venv ...
    echo ========================================================
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
) else (
    echo [2/3] 已检测到本地虚拟环境 .venv
)

echo ========================================================
echo   [3/3] 正在安装项目依赖 (requirements.txt) ...
echo ========================================================
".venv\Scripts\pip.exe" install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
if errorlevel 1 (
    echo 镜像源安装异常，正在回退至官方 PyPI 重试...
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络连接。
        pause
        exit /b 1
    )
)

echo.
echo ========================================================
echo   环境配置完成！
echo   - Web 调试模式: 双击 [启动Demo.bat]
echo   - Windows 桌面端: 双击 [启动Windows桌面版(快速直启).bat]
echo   - 打包独立 EXE: 双击 [打包Windows客户端.bat]
echo ========================================================
if "%1"=="--no-pause" exit /b 0
pause
