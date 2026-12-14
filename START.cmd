@echo off
setlocal
cd /d "%~dp0"
if exist "C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1205-1369-0_26.1205.1369.0_x64__3k8sg7r9htsxt\dependencies\python\python.exe" (
  set "PYTHONPATH=%~dp0vendor"
  "C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1205-1369-0_26.1205.1369.0_x64__3k8sg7r9htsxt\dependencies\python\python.exe" app.py %*
) else (
  py -3 -c "import flask,openpyxl,reportlab" >nul 2>&1
  if errorlevel 1 py -3 -m pip install -r requirements.txt
  if errorlevel 1 goto failed
  py -3 app.py %*
)
if errorlevel 1 goto failed
exit /b
:failed
pause
exit /b 1
