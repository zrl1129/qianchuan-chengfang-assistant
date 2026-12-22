@echo off
chcp 65001 >nul
title 千川 · 登录窗口（只在登录失效时用一次）
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo 缺少运行环境：%~dp0.venv
  pause
  exit /b 1
)
"%PY%" "%~dp0read_chengfang.py" --login
echo.
pause
