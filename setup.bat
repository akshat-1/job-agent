@echo off
rem Windows launcher for the setup wizard (needs Python 3.11+ from python.org or the Microsoft Store).
cd /d "%~dp0"
where py >nul 2>nul && (py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" && (py -3 setup_wizard.py %* & goto :end))
where python >nul 2>nul && (python -c "import sys; sys.exit(sys.version_info < (3, 11))" && (python setup_wizard.py %* & goto :end))
echo Python 3.11 or newer is required: https://www.python.org/downloads/
:end
pause
