@echo off
chcp 65001 >nul
rem PolySub 啟動（UI 行程）。第一次請先執行 setup.bat
cd /d "%~dp0"
if not exist venv-ui\Scripts\pythonw.exe (
  echo 找不到 venv-ui，請先執行 setup.bat
  pause
  exit /b 1
)
start "" venv-ui\Scripts\pythonw.exe -m app.main %*
