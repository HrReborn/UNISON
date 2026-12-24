@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal
set "APP_NAME=CAD智能识图排版工作台"
if exist "dist\%APP_NAME%\data" set "APP_NAME=CAD智能识图排版工作台-识图优化版"
if exist "dist\%APP_NAME%\data" set "APP_NAME=CAD智能识图排版工作台-%RANDOM%"
if exist "dist\%APP_NAME%\data" exit /b 1

if not exist ".venv\Scripts\pyinstaller.exe" (
    echo 正在初始化环境与打包工具...
    call "%~dp0setup_env.bat" --no-pause
    if errorlevel 1 exit /b 1
)

echo ========================================================
echo   正在打包 Windows 独立桌面客户端 (.exe)...
echo ========================================================
"%~dp0.venv\Scripts\pyinstaller.exe" --noconfirm --clean --onedir --noconsole ^
  --name "%APP_NAME%" ^
  --icon "%~dp0demo\app.ico" ^
  --paths "%~dp0demo" ^
  --add-data "%~dp0demo\static;static" ^
  --collect-all webview ^
  --collect-all rapidocr ^
  --copy-metadata rapidocr ^
  --collect-all onnxruntime ^
  --collect-all pythonnet ^
  --collect-all clr_loader ^
  --distpath "%~dp0dist" ^
  --workpath "%~dp0build" ^
  --specpath "%~dp0build" ^
  "%~dp0demo\desktop_app.py"

if errorlevel 1 (
    echo [错误] 打包失败，请查看上方日志。
    pause
    exit /b 1
)

echo.
echo ========================================================
echo   打包成功！输出目录:
echo   %~dp0dist\%APP_NAME%\%APP_NAME%.exe
echo ========================================================
pause
