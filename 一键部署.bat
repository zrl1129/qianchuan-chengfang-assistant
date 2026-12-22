@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 千川乘方助手 · 一键部署

echo ============================================
echo   千川乘方助手 · 一键部署
echo   只装依赖 + 生成配置文件，不改动系统浏览器
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [缺少] 没有找到 Python。请先安装 Python 3.10 及以上版本（安装时勾选 Add python.exe to PATH）。
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 创建独立运行环境 .venv ...
  python -m venv .venv
  if errorlevel 1 (
    echo [失败] 创建虚拟环境失败。
    pause
    exit /b 1
  )
) else (
  echo [1/3] 已存在 .venv，跳过创建。
)

echo [2/3] 安装 playwright（走阿里云镜像，只需几十秒）...
".venv\Scripts\python.exe" -m pip install --upgrade pip -i https://mirrors.aliyun.com/pypi/simple/ >nul 2>nul
".venv\Scripts\python.exe" -m pip install playwright -i https://mirrors.aliyun.com/pypi/simple/
if errorlevel 1 (
  echo [失败] 安装 playwright 失败，请检查网络后重新运行本脚本。
  pause
  exit /b 1
)

if not exist "config.json" (
  echo [3/3] 生成 config.json（来自 config.example.json）...
  copy /Y "config.example.json" "config.json" >nul
  echo.
  echo   ^>^> 请用记事本打开 config.json，把 aavid 改成你的千川账户ID，ai_key 改成你的 AI 密钥（不填也能用）^<^<
) else (
  echo [3/3] 已存在 config.json，保留不动。
)

echo.
echo 部署完成！使用顺序：
echo   1) 首次或登录失效：双击「登录千川.bat」扫码登录（工具专用窗口）
echo   2) 平时直接双击「双击看乘方赔付.bat」生成体检报告
echo.
pause
