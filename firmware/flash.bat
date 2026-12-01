@echo off
REM Compile and upload the Sunny robot firmware to the board on COM12 (or the port given as %1).
REM Close the backend / Serial Monitor first: only one program can use the COM port.
setlocal
set "CLI=C:\Program Files\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe"
set "FQBN=esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M,PartitionScheme=huge_app,CDCOnBoot=default,DebugLevel=none"
set "PORT=%~1"
if "%PORT%"=="" set "PORT=COM12"
set "BUILD=%TEMP%\sunny_robot_build"
cd /d "%~dp0"

echo Compiling (the first build can take several minutes)...
"%CLI%" compile -b %FQBN% --build-path "%BUILD%" robot
if errorlevel 1 goto fail

echo Uploading to %PORT%...
"%CLI%" upload -b %FQBN% -p %PORT% --input-dir "%BUILD%" robot
if errorlevel 1 goto fail

echo.
echo Done. The robot restarts and shows "Sunny / connecting..." then sleepy eyes until the laptop connects.
pause
exit /b 0

:fail
echo.
echo FAILED. Check the USB cable (CH343 port), that nothing else has %PORT% open, and try again.
echo If upload keeps failing: hold BOOT (DONE button), press RST, release BOOT, run this again.
pause
exit /b 1
