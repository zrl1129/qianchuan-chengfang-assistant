@echo off
chcp 65001 >nul
title 千川乘方 · 自动决策清单
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo 缺少运行环境：%~dp0.venv
  pause
  exit /b 1
)
echo.
echo 先双击「双击看乘方赔付.bat」抓取今天最新数据，再运行本清单。
echo.
"%PY%" "%~dp0auto_ops.py"
echo.
echo 清单已生成在 auto_ops_logs 文件夹，双击最新的 .html 用浏览器打开。
echo 本工具只做决策与清单，不自动改后台；每条计划都带直达链接。
pause
