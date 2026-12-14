@echo off
call "%~dp0..\start.bat" --demo %*
exit /b %errorlevel%
