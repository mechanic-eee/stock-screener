# Daily review routine — run the post-scan loop in one shot:
#   track.py  (how seeds/positions are doing) + monitor.py (held thesis-breaks).
# ASCII-only on purpose (no Korean here) so it needs no UTF-8 BOM; the Python
# scripts emit their own UTF-8 Korean output.
#
#   pwsh scripts/daily.ps1            # review
#   pwsh scripts/daily.ps1 -Telegram # also push monitor alerts to Telegram
param([switch]$Telegram)

$ErrorActionPreference = "Continue"

# Python prints UTF-8 Korean; a hidden scheduled window decodes it as cp949 and
# the transcript ends up unreadable ("?????"), hiding even the sent/failed line.
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$env:PYTHONIOENCODING = "utf-8"

# Append a transcript so a scheduled (hidden-window) run is diagnosable; keep
# the log bounded (~200KB) so it never grows unattended. The parentheses finish the
# read before the write: without them Set-Content fails ("used by another process"),
# and that error also skipped Start-Transcript (no log from 2026-09-18 to 2026-12-23).
$logPath = Join-Path $PSScriptRoot "..\..\stock-investing\monitor-log.txt"
try {
    if ((Test-Path $logPath) -and ((Get-Item $logPath).Length -gt 200KB)) {
        (Get-Content $logPath -Tail 500 -Encoding utf8) | Set-Content $logPath -Encoding utf8
    }
} catch {}
try { Start-Transcript -Path $logPath -Append | Out-Null } catch {}

$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

# Track failures so the scheduled task shows a real result instead of always 0
# (audit finding 12: swallowed failures made 'Last Run Result' always success).
$fail = 0

# Kill leftovers from a previous run before starting. 2026-09-08 incident: a step
# ran 4h (stale sidecar -> live DART calls), Task Scheduler killed the parent pwsh
# at its ExecutionTimeLimit but the python child survived as an orphan and pushed
# Telegram messages at 21:00. Orphans also fight over the SQLite cache.
# Only the scripts THIS file launches (review/track/monitor/trader daily), by full path:
# the old "*stock-screener*scripts*" pattern matched the venv path itself, so it also
# killed the live watcher (trader.py watch) and the Streamlit app.
$stepPattern = [regex]::Escape($PSScriptRoot) + '\\((review|track|monitor|ledger|paper_arms)\.py|trader\.py"?\s+daily)\b'
$mine = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and ($_.CommandLine -replace '/', '\') -match $stepPattern }
foreach ($o in $mine) {
    Write-Host "cleanup: killing leftover python pid $($o.ProcessId)" -ForegroundColor Yellow
    & taskkill /PID $o.ProcessId /T /F 2>&1 | Out-Null
}


# Native exe stdout bypasses Start-Transcript unless routed through the host —
# the log had empty TRACK/MONITOR sections until 2026-07-19 (audit finding).

# Outside monitor (optional: .env HEALTHCHECK_URL, e.g. healthchecks.io). "start" now,
# "ok"/"fail" after the LAST step: review.py used to ping right after its Telegram send,
# so a hung or crashed TRADER (the stop / take-profit check) still looked healthy from
# outside. A start with no end = the run never finished; nothing at all = the PC was off.
# healthcheck.py always exits 0 and prints no address.
$hc = Join-Path $PSScriptRoot "healthcheck.py"
$codes = [ordered]@{}
if (Test-Path $hc) { & $py $hc start 2>&1 | Out-Host }

# REVIEW runs FIRST: it is the only daily heartbeat for the LOCAL watchdog (writes
# data/last_heartbeat.json after a successful send), so it must not sit behind
# track+monitor inside the 30-minute ExecutionTimeLimit (observed 11-15 min total).
Write-Host "=== REVIEW (personal holdings: discipline dashboard) ===" -ForegroundColor Cyan
$rev = @((Join-Path $PSScriptRoot "review.py"))
if ($Telegram) { $rev += "--telegram" }
& $py $rev 2>&1 | Out-Host
$codes["review"] = $LASTEXITCODE
if ($LASTEXITCODE -ne 0) { $fail = 1 }

# TRADER runs right after REVIEW: exit rules (stop / take-profit) -> orders. Default mode is
# paper (no real orders); see docs/trading-architecture.md. Exit 2 = config error.
Write-Host "`n=== TRADER (exit rules: judge completed bars, place/refresh exit orders) ===" -ForegroundColor Cyan
$trd = @((Join-Path $PSScriptRoot "trader.py"), "daily")
if ($Telegram) { $trd += "--telegram" }
& $py $trd 2>&1 | Out-Host
$codes["trader"] = $LASTEXITCODE
if ($LASTEXITCODE -ne 0) { $fail = 1 }

Write-Host "`n=== TRACK (seeds / positions: return, days, stop distance) ===" -ForegroundColor Cyan
& $py (Join-Path $PSScriptRoot "track.py") 2>&1 | Out-Host
$codes["track"] = $LASTEXITCODE
if ($LASTEXITCODE -ne 0) { $fail = 1 }

Write-Host "`n=== MONITOR (system positions: stop breach / distress / weekly report) ===" -ForegroundColor Cyan
$mon = @((Join-Path $PSScriptRoot "monitor.py"))
# review.py provides the daily heartbeat; keep monitor's alerts + Monday weekly report
if ($Telegram) { $mon += "--telegram"; $mon += "--no-heartbeat" }
& $py $mon 2>&1 | Out-Host
$codes["monitor"] = $LASTEXITCODE
if ($LASTEXITCODE -ne 0) { $fail = 1 }

# Year-end tax notice (December only, at most once a day; ledger.py decides and always exits 0).
# Not a step of the job: it is kept out of $codes/$fail so a failed notice never marks the run as failed.
$led = Join-Path $PSScriptRoot "ledger.py"
if ($Telegram -and (Test-Path $led)) {
    Write-Host "`n=== TAX NOTICE (December: exemption left, year-end cut-off) ===" -ForegroundColor Cyan
    try { & $py $led --notify 2>&1 | Out-Host } catch { Write-Host "tax notice: skipped - $_" }
}

# Paper arms (record only, 2027-01 quarterly review): save the ranking as of tonight, point in time, so that three
# alternatives can be judged at the end of March. Not a step of the job: kept out of $codes/$fail, and
# paper_arms.py always exits 0. No orders, no Telegram. It reads the published snapshot (the same
# three files the review step downloads; nothing is sent). Its dated file lands in
# ..\stock-investing\data\paper_arms and rides the journal commit below.
$pa = Join-Path $PSScriptRoot "paper_arms.py"
if (Test-Path $pa) {
    Write-Host "`n=== PAPER ARMS (record only: the ranking as of tonight) ===" -ForegroundColor Cyan
    try { & $py $pa --operating-source 2>&1 | Out-Host } catch { Write-Host "paper arms: skipped - $_" }
}

# Every step has returned: tell the outside monitor how it went (step names and exit codes only).
if (Test-Path $hc) {
    $note = ($codes.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join " "
    $how = "ok"
    if ($fail -ne 0) { $how = "fail" }
    & $py $hc $how --note $note 2>&1 | Out-Host
}

Write-Host "`n=== REMINDER ===" -ForegroundColor Yellow
Write-Host " - Curate WATCHLIST 보류 rows (fill thesis/stop/catalyst, set 관심)."
Write-Host " - Record buys/exits:  decide.py --ticker <T> [--action 청산 --exit <px>]"
Write-Host " - Deploy when the index is above its 200DMA (see the daily alert 시장: line)."

# Journal history: stock-investing is a PRIVATE git repo (2026-09-06). Snapshot the day
# (TRACKING/DECISIONS/CONTROL/planned_events/account_state) so nothing is lost to a bad
# hand edit or a crash. Best-effort: never fails the task, never blocks on prompts.
# Screener side: only the runtime state files churn daily (EDGAR seen sets, the
# heartbeat). They are versioned too ("모든 정보 깃에", 2026-09-06) but committed
# explicitly by path so nothing unexpected rides along on a public repo.
$scr = Join-Path $PSScriptRoot ".."
if (Test-Path (Join-Path $scr ".git")) {
    try {
        $state = @("data/edgar_seen.json", "data/review_edgar_seen.json", "data/last_heartbeat.json")
        & git -C $scr add -- $state 2>&1 | Out-Null
        $staged = & git -C $scr diff --cached --name-only
        if ($staged) {
            & git -C $scr -c commit.gpgsign=false commit -q -m ("state: daily run " + (Get-Date -Format "yyyy-MM-dd")) 2>&1 | Out-Null
            & git -C $scr push -q origin main 2>&1 | Out-Host
            Write-Host "screener state: committed + pushed"
        }
    } catch { Write-Host "screener state: git step failed - $_" }
}

$inv = Join-Path $PSScriptRoot "..\..\stock-investing"
if (Test-Path (Join-Path $inv ".git")) {
    try {
        # never push the broker access-token cache or lock files, even to a private repo
        & git -C $inv add -A -- . ":(exclude)*kis_token*" ":(exclude)*toss_token*" ":(exclude)*.lock" 2>&1 | Out-Null
        & git -C $inv -c commit.gpgsign=false commit -q -m ("daily " + (Get-Date -Format "yyyy-MM-dd HH:mm")) 2>&1 | Out-Null
        & git -C $inv push -q origin main 2>&1 | Out-Host
        Write-Host "journal: committed + pushed (stock-investing)"
    } catch { Write-Host "journal: git step failed - $_" }
}

try { Stop-Transcript | Out-Null } catch {}
if ($fail -ne 0) { exit 1 }   # surface any step failure to Task Scheduler
