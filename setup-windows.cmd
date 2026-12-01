@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHON_EXE=python"
set "PYTHON_ARGS="
where py >nul 2>&1 && set "PYTHON_EXE=py" && set "PYTHON_ARGS=-3"
if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Python\bin\python.exe" && set "PYTHON_ARGS="
"%PYTHON_EXE%" %PYTHON_ARGS% --version || (
  echo Python 3.10 or newer was not found. Install Python and reopen this window.
  exit /b 1
)
if not exist "backend\.venv-win\Scripts\python.exe" (
  "%PYTHON_EXE%" %PYTHON_ARGS% -m venv "backend\.venv-win" || exit /b 1
)
"backend\.venv-win\Scripts\python.exe" -m pip install --upgrade pip || exit /b 1
"backend\.venv-win\Scripts\python.exe" -m pip install --only-binary=:all: -r "backend\requirements.txt" -r "backend\requirements-dev.txt" || exit /b 1
pushd backend
".venv-win\Scripts\python.exe" -m app.train || (popd & exit /b 1)
popd
if exist "frontend\dist\index.html" (
  echo Using the included production frontend build.
) else (
  where npm >nul 2>&1 || (
    echo Node.js LTS was not found and the production frontend build is missing.
    exit /b 1
  )
  pushd frontend
  call npm ci --cache .npm-cache || (popd & exit /b 1)
  call npm run build || (popd & exit /b 1)
  popd
)
echo Setup complete. Run run-backend.cmd and open http://127.0.0.1:8000
