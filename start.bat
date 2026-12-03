@echo off
REM Starts everything for the demo: backend (talks to Sunny over USB) + dashboard, then opens the browser.
REM Close the Arduino Serial Monitor first: only one program can use COM12.
cd /d "%~dp0"
start "Sunny backend" cmd /k "cd /d %~dp0backend && run.bat"
start "Sunny dashboard" cmd /k "cd /d %~dp0frontend && npm run dev"
REM WhatsApp family group reader (optional; link it from the Family messages tab)
if exist "%~dp0whatsapp\node_modules" start "Sunny WhatsApp bridge" cmd /k "cd /d %~dp0whatsapp && npm start"
echo Waiting for the dashboard to start...
timeout /t 12 /nobreak >nul
start "" http://localhost:3000/dashboard
