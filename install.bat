@echo off
chcp 65001 >nul 2>&1
title Audio Tag Bot - Setup
setlocal
cd /d "%~dp0"

echo.
echo   ======================================================
echo     🎵  بوت تعديل بيانات الملفات الصوتية
echo        تثبيت وتشغيل تلقائي (Windows)
echo   ======================================================
echo.

where powershell >nul 2>&1
if %errorlevel%==0 (
  if exist "%~dp0install.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
  ) else (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/mostafaYasserDev/audio-tag-bot/main/install.ps1 | iex"
  )
) else (
  echo PowerShell مش موجود على الجهاز ده. افتح PowerShell وشغّل:
  echo   irm https://raw.githubusercontent.com/mostafaYasserDev/audio-tag-bot/main/install.ps1 ^| iex
)
echo.
pause
