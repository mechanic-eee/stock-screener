@echo off
REM ===========================================================
REM  Stock screener dashboard launcher (localhost only)
REM  Usage: double-click this file.
REM   - A console window opens; the browser opens shortly after.
REM   - To stop: close this window, or press Ctrl+C here.
REM  (ASCII-only on purpose: .bat files are read in the OEM
REM   codepage, so Korean text here would be garbled.)
REM ===========================================================

cd /d "%~dp0"
set PYTHONUTF8=1

REM Load the fresh daily-scanned candidates (KR + US) from the cloud data branch
REM so a double-click always shows the latest snapshot without a local scan.
REM (You can still switch to "live scan" in the sidebar.)
set SNAPSHOT_URL=https://raw.githubusercontent.com/mechanic-eee/stock-screener/data/candidates.parquet

REM Show the holdings / orders / engine pages. They read the private journal and can
REM send orders, so they are registered only when this is set, and the server below
REM listens on this PC only (127.0.0.1). Never set TRADING_UI on the hosted app.
set TRADING_UI=1
REM Going back and forth between pages keeps the screener settings by writing them to
REM session state; this only silences Streamlit's console note about that.
set STREAMLIT_GLOBAL_DISABLE_WIDGET_STATE_DUPLICATION_WARNING=true

if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] .venv not found. Run these once first:
  echo    python -m venv .venv
  echo    .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)

REM One copy at a time. Windows lets a second copy listen on the same address without an error,
REM and the browser then keeps talking to the OLD copy (old code after an update, in a window
REM that can send orders). The guard stops a copy of this app that is already running and says
REM so; it exits 1 only when it could not clear the address, and then nothing is started.
if exist "scripts\app_guard.py" (
  ".venv\Scripts\python.exe" "scripts\app_guard.py" --port 8501
  if errorlevel 1 (
    echo.
    echo [STOP] The app was not started. See the message above.
    pause
    exit /b 1
  )
)

REM No file watcher: an update (git pull) while the app is open must not mix old and new code
REM in a window that can send orders. Start the app again after an update.
echo Starting screener dashboard... opening http://localhost:8501
".venv\Scripts\python.exe" -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false --client.toolbarMode viewer --server.runOnSave false --server.fileWatcherType none

echo.
echo Server stopped.
pause
