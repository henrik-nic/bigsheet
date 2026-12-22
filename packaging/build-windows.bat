@echo off
rem Builds BigSheet.exe on a Windows PC. Needs Python 3.13 from python.org.
cd /d "%~dp0.."
py -3.13 -m venv .venv-win || (echo Install Python 3.13 from python.org first. & pause & exit /b 1)
.venv-win\Scripts\python -m pip install -q -r packaging\requirements-app.txt || (pause & exit /b 1)
.venv-win\Scripts\python packaging\build.py || (pause & exit /b 1)
echo.
echo Done. Copy the whole folder dist\BigSheet where you want it, then start BigSheet.exe.
explorer dist\BigSheet
pause
