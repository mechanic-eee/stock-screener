# 휴대폰에서 보유·주문 화면 보기 (Tailscale)
#
#   powershell -ExecutionPolicy Bypass -File scripts\remote-access.ps1 on       # 켜기(비밀번호가 없으면 물어본다)
#   powershell -ExecutionPolicy Bypass -File scripts\remote-access.ps1 off      # 끄기
#   powershell -ExecutionPolicy Bypass -File scripts\remote-access.ps1          # 상태
#
# tailscale serve는 내 tailnet(같은 계정으로 로그인한 기기)에만 연다. 인터넷에 공개하는 funnel은 쓰지 않는다.
# 자세한 순서: docs\휴대폰에서-보기.md
param([ValidateSet('on', 'off', 'status')][string]$Action = 'status')

try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$port = 8501
$target = "http://127.0.0.1:$port"
$envFile = Join-Path $PSScriptRoot '..\.env'

function Test-RemotePassword {
    (Test-Path $envFile) -and [bool](Select-String -Path $envFile -Pattern '^\s*REMOTE_PASSWORD\s*=\s*\S{8,}' -Quiet)
}

function Read-Secret([string]$prompt) {
    $sec = Read-Host $prompt -AsSecureString
    if (-not $sec) { return '' }
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

function Set-RemotePassword {
    # 물어볼 수 없는 창(입력이 연결되지 않은 실행)에서는 묻지 않는다
    if ([Console]::IsInputRedirected -and -not $env:REMOTE_ACCESS_ASK) { return $false }
    Write-Host '휴대폰에서 열 때 물어볼 비밀번호를 정하세요. 8자 이상, 영문·숫자·기호(! @ % ^ * _ + = . , ? ~ : -)만 됩니다.'
    foreach ($try in 1..3) {
        $p = [string](Read-Secret '비밀번호(입력해도 보이지 않습니다)')
        if ($p -notmatch '^[A-Za-z0-9!@%^*_+=.,?~:-]{8,64}$') { Write-Host '조건에 맞지 않습니다.' -ForegroundColor Yellow; continue }
        if ($p -cne [string](Read-Secret '한 번 더')) { Write-Host '두 번 입력한 값이 다릅니다.' -ForegroundColor Yellow; continue }
        $text = if (Test-Path $envFile) { [IO.File]::ReadAllText($envFile) } else { '' }
        $line = '(?m)^[ \t]*REMOTE_PASSWORD[ \t]*=[^\r\n]*'
        if ($text -match $line) { $text = [regex]::Replace($text, $line, "REMOTE_PASSWORD=$p") }
        else { $text = $text.TrimEnd() + "`r`n`r`nREMOTE_PASSWORD=$p`r`n" }
        [IO.File]::WriteAllText($envFile, $text.TrimStart(), (New-Object Text.UTF8Encoding $false))
        if (-not (Test-RemotePassword)) { Write-Host '.env 파일에 저장하지 못했습니다.' -ForegroundColor Red; return $false }
        Write-Host '비밀번호를 .env 파일에 저장했습니다(이 PC에만 있고 깃에는 올라가지 않습니다).' -ForegroundColor Green
        return $true
    }
    return $false
}

$cmd = Get-Command tailscale -ErrorAction SilentlyContinue
$ts = if ($cmd) { $cmd.Source } else { Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe' }
if (-not (Test-Path $ts)) {
    Write-Host '이 PC에 Tailscale이 없습니다. 먼저 설치하세요:' -ForegroundColor Yellow
    Write-Host '  winget install --id Tailscale.Tailscale -e'
    exit 1
}

if ($Action -eq 'off') {                                  # 로그인이 풀려 있어도 끌 수는 있어야 한다
    & $ts serve "--http=$port" $target off
    $code = $LASTEXITCODE
    if ($code -ne 0) { Write-Host 'Tailscale이 끄기를 거절했습니다(이미 꺼져 있으면 정상). 확인: tailscale serve status' -ForegroundColor Yellow; exit 1 }
    Write-Host '껐습니다. 휴대폰에서 열리지 않습니다.' -ForegroundColor Green
    exit 0
}

$state = $null
try { $state = (& $ts status --json 2>$null | Out-String | ConvertFrom-Json) } catch {}
if (-not $state -or $state.BackendState -ne 'Running') {
    Write-Host 'Tailscale에 로그인되어 있지 않습니다. 작업 표시줄의 Tailscale 아이콘에서 로그인한 뒤 다시 실행하세요.' -ForegroundColor Yellow
    exit 1
}
$full = ([string]$state.Self.DNSName).TrimEnd('.').ToLower()      # Tailscale은 이 이름으로 온 요청만 받는다(IP 주소는 404)
$url = "http://${full}:$port"
if (-not $full -or $state.CurrentTailnet.MagicDNSEnabled -eq $false) {
    Write-Host 'Tailscale 관리 화면(login.tailscale.com/admin/dns)에서 MagicDNS를 켜야 휴대폰이 이 PC의 이름을 찾습니다.' -ForegroundColor Yellow
    exit 1
}

if ($Action -eq 'on') {
    if (-not (Test-RemotePassword) -and -not (Set-RemotePassword)) {
        Write-Host '비밀번호가 없어 켜지 않았습니다. 이 명령을 PowerShell 창에서 직접 실행하면 물어봅니다.' -ForegroundColor Yellow
        exit 1
    }
    & $ts serve --bg "--http=$port" $target
    if ($LASTEXITCODE -ne 0) { Write-Host 'Tailscale이 연결을 열지 못했습니다. 위 메시지를 확인하세요.' -ForegroundColor Red; exit 1 }
    Write-Host ''
    Write-Host '켰습니다. PC에서 앱(바탕화면 아이콘)을 연 채로, 휴대폰에서 이 주소를 여세요:' -ForegroundColor Green
    Write-Host "  $url"
    Write-Host '휴대폰에서 비밀번호를 묻지 않으면 바로 끄고(off) 알려 주세요. 묻는 것이 정상입니다.'
    exit 0
}

$running = $false
try { $c = New-Object Net.Sockets.TcpClient; $running = $c.ConnectAsync('127.0.0.1', $port).Wait(700); $c.Close() } catch {}
$on = $false
try { $on = [bool]((& $ts serve status --json 2>$null | Out-String | ConvertFrom-Json).TCP."$port") } catch {}
Write-Host ("휴대폰 연결 : " + $(if ($on) { '켜짐' } else { '꺼짐 (켜기: remote-access.ps1 on)' }))
Write-Host ("휴대폰 주소 : " + $url)
Write-Host ("비밀번호     : " + $(if (Test-RemotePassword) { '설정됨' } else { '없음 — 밖에서 열리지 않습니다' }))
Write-Host ("앱           : " + $(if ($running) { '실행 중' } else { '꺼짐 — 바탕화면 아이콘으로 여세요' }))
