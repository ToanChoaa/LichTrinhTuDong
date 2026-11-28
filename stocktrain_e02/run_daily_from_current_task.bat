@echo off
setlocal
cd /d "%~dp0.."
rem Dung moi truong ao cua du an nay: .venv-1 (hien tai), roi .venv, cuoi cung moi la python he thong.
set PYTHONUTF8=1
if exist ".venv-1\Scripts\python.exe" (
    ".venv-1\Scripts\python.exe" -m stocktrain_e02.daily_pipeline
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m stocktrain_e02.daily_pipeline
) else (
    python -m stocktrain_e02.daily_pipeline
)
exit /b %ERRORLEVEL%
