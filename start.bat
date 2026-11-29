@echo off
chcp 65001 >nul
title context-guard - Long Task Harness
cd /d "%~dp0"

echo ============================================================
echo  context-guard - local Ollama long-task harness
echo ============================================================
echo.

REM ---- Check Ollama ----
curl -s -m 3 http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
  echo [!] Ollama not running.
  echo     Please start Ollama first (https://ollama.com), then run this again.
  echo.
  echo     Optional: for 32GB VRAM cards, start with KV q8_0:
  echo       set OLLAMA_KV_CACHE_TYPE=q8_0
  echo       ollama serve
  echo.
  pause
  exit /b 1
) else (
  echo [OK] Ollama is running.
)

REM ---- Start guard ----
echo [OK] Starting context-guard on http://127.0.0.1:11435
echo.
echo Point any Agent's API base_url to: http://127.0.0.1:11435/v1
echo API key can be anything, e.g. "ollama"
echo.
echo Press Ctrl+C to stop the guard.
echo ============================================================
python context_guard.py
pause
