@echo off
chcp 65001 >nul
title 千川乘方 · 赔付体检（AI 版）
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo 缺少运行环境：%~dp0.venv
  echo 请把这张截图发我处理。
  pause
  exit /b 1
)
"%PY%" "%~dp0read_chengfang.py"
if errorlevel 1 (
  echo.
  echo 读取失败：请把上面最后一行提示截图发我。
  pause
)
