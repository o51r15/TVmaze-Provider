@echo off
rem Builds windows\dist\tvmaze-provider.exe from this checkout.
rem Needs Python 3.9+. Set PYTHON to pick one, e.g.
rem   set PYTHON=C:\Python312\python.exe
rem The Microsoft Store Python is best avoided for PyInstaller builds.
rem Uses its own venv in windows\.venv.
setlocal
if "%PYTHON%"=="" set PYTHON=python
set ROOT=%~dp0..
set WIN=%~dp0
cd /d "%ROOT%" || exit /b 1

if not exist "%WIN%.venv\Scripts\python.exe" (
  "%PYTHON%" -m venv "%WIN%.venv" || exit /b 1
)
set PY=%WIN%.venv\Scripts\python.exe
"%PY%" -m pip install -q --upgrade pip || exit /b 1
"%PY%" -m pip install -q -r requirements.txt -r windows\requirements-windows.txt || exit /b 1

echo == tests
"%PY%" tests\test_provider.py || exit /b 1

echo == build
"%PY%" -m PyInstaller --noconfirm --clean --onefile --console ^
  --name tvmaze-provider ^
  --paths "%ROOT%" ^
  --add-data "%ROOT%\.env.example;." ^
  --distpath "%WIN%dist" --workpath "%WIN%build" --specpath "%WIN%build" ^
  "%WIN%launcher.py" || exit /b 1

echo.
echo Built %WIN%dist\tvmaze-provider.exe
