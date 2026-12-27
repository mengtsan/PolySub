@echo off
chcp 65001 >nul
rem 單元測試 + 無頭模擬（只需要 Python 標準函式庫）
cd /d "%~dp0"
set PY=venv-ui\Scripts\python.exe
if not exist %PY% set PY=python
%PY% -m unittest discover -s tests -v
%PY% -m app.sim
