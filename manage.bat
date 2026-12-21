@echo off
setlocal
cd /d "%~dp0"
set "MANAGE_COMMAND=%~1"
set "MANAGE_TARGET=%~2"
if "%MANAGE_COMMAND%"=="" set "MANAGE_COMMAND=status"
if "%MANAGE_TARGET%"=="" set "MANAGE_TARGET=all"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw = Get-Content -LiteralPath '%~f0' -Encoding UTF8 -Raw; $marker = '# >>> MANAGE_PS_BEGIN'; $code = $raw.Substring($raw.LastIndexOf($marker) + $marker.Length); Invoke-Expression $code"
exit /b %ERRORLEVEL%

# >>> MANAGE_PS_BEGIN
$ErrorActionPreference = "Stop"
try {
    chcp 65001 > $null
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {
}

$Command = $env:MANAGE_COMMAND
$Target = $env:MANAGE_TARGET
$ProjectRoot = (Get-Location).Path
$RuntimeDir = Join-Path $ProjectRoot ".runtime"
$BackendDir = Join-Path $ProjectRoot "backend"
$FrontendDir = Join-Path $ProjectRoot "frontend"
$BackendPort = 9010
$FrontendPort = 5173
$BackendHost = "127.0.0.1"
$ListenAddress = "0.0.0.0"

function Show-Usage {
    Write-Host ""
    Write-Host "AcademicTranslate 项目管理"
    Write-Host "Usage: manage.bat [setup|start|stop|status|restart] [all|backend|frontend]"
    Write-Host "Linux: ./manage.sh [setup|start|stop|status|restart] [all|backend|frontend]"
    Write-Host ""
    Write-Host "Examples:"
    Write-Host "  manage.bat setup"
    Write-Host "  manage.bat start"
    Write-Host "  manage.bat status"
    Write-Host "  manage.bat stop"
    Write-Host "  manage.bat restart backend"
    Write-Host ""
}

$LogDir = Join-Path $ProjectRoot "logs"

function Ensure-RuntimeDir {
    if (-not (Test-Path $RuntimeDir)) {
        New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
    }
}

function Ensure-LogDir {
    if (-not (Test-Path $LogDir)) {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    }
}

function Get-PidFile([string]$Name) { Join-Path $RuntimeDir "$Name.pid" }
function Get-LogPointer([string]$Name) { Join-Path $RuntimeDir "$Name.logpath" }
function Get-LogFile([string]$Name) {
    if ($Name -eq "backend") {
        $pointer = Get-LogPointer $Name
        if (Test-Path $pointer) {
            $saved = (Get-Content $pointer -Raw).Trim()
            if ($saved) { return $saved }
        }
        $latest = Get-ChildItem -Path $LogDir -Filter "AcademicTranslate-*.log" -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending |
            Select-Object -First 1
        if ($latest) { return $latest.FullName }
        return $LogDir
    }
    return (Join-Path $RuntimeDir "$Name.log")
}

function Read-Pid([string]$Name) {
    $file = Get-PidFile $Name
    if (-not (Test-Path $file)) { return $null }
    $raw = (Get-Content $file -Raw).Trim()
    if (-not $raw) { return $null }
    try { return [int]$raw } catch { return $null }
}

function Write-Pid([string]$Name, [int]$ProcessId) {
    Ensure-RuntimeDir
    Set-Content -Path (Get-PidFile $Name) -Value $ProcessId -Encoding ascii
}

function Clear-Pid([string]$Name) {
    $file = Get-PidFile $Name
    if (Test-Path $file) { Remove-Item $file -Force }
}

function Test-ProcessRunning([int]$ProcessId) {
    if ($ProcessId -le 0) { return $false }
    try {
        $p = Get-Process -Id $ProcessId -ErrorAction Stop
        return $null -ne $p
    } catch {
        return $false
    }
}

function Get-ListeningPids([int]$Port) {
    $pids = @()
    try {
        $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conns) {
            if ($c.OwningProcess) { $pids += [int]$c.OwningProcess }
        }
    } catch {
        $lines = netstat -ano | Select-String ":$Port\s+.*LISTENING"
        foreach ($line in $lines) {
            $parts = ($line.ToString() -split "\s+") | Where-Object { $_ }
            if ($parts.Count -ge 5) { $pids += [int]$parts[-1] }
        }
    }
    return @($pids | Select-Object -Unique)
}

function Test-HttpOk([string]$Url, [int]$TimeoutSec = 2) {
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500)
    } catch {
        return $false
    }
}

function Get-BackendPython {
    $venvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) { return $venvPython }
    return $null
}

function Get-ConfiguredBackendPort {
    $python = Get-BackendPython
    if (-not $python) { return 9010 }
    Push-Location $BackendDir
    try {
        $port = & $python -m app.serve local port
        if ($LASTEXITCODE -ne 0) { throw "读取 local 配置失败" }
        return [int]$port
    } finally { Pop-Location }
}

function Get-ServiceStatus([string]$Name, [int]$Port, [string]$HealthUrl) {
    $pidVal = Read-Pid $Name
    $pidAlive = $false
    if ($null -ne $pidVal) { $pidAlive = Test-ProcessRunning $pidVal }
    $portPids = Get-ListeningPids $Port
    $portOpen = $portPids.Count -gt 0
    $healthOk = $false
    if ($HealthUrl -and $portOpen) { $healthOk = Test-HttpOk $HealthUrl }
    $state = "stopped"
    if ($healthOk) { $state = "running" }
    elseif ($portOpen -or $pidAlive) { $state = "starting_or_unhealthy" }
    return [pscustomobject]@{
        Name = $Name; State = $state; Pid = $pidVal; PidAlive = $pidAlive
        Port = $Port; PortOpen = $portOpen; PortPids = ($portPids -join ",")
        HealthOk = $healthOk; LogFile = (Get-LogFile $Name)
    }
}

function Stop-Tree([int]$ProcessId) {
    if ($ProcessId -le 0) { return }
    & taskkill /PID $ProcessId /T /F 2>$null | Out-Null
}

function Stop-ServiceByName([string]$Name) {
    $pidVal = Read-Pid $Name
    if ($null -ne $pidVal -and (Test-ProcessRunning $pidVal)) {
        Write-Host "[stop] 停止 $Name (pid=$pidVal)"
        Stop-Tree $pidVal
    }
    Clear-Pid $Name
}

function Start-Backend {
    Ensure-RuntimeDir
    $status = Get-ServiceStatus "backend" $BackendPort "http://$BackendHost`:$BackendPort/api/health"
    if ($status.State -eq "running") {
        Write-Host "[start] 后端已在运行 (port=$BackendPort)"
        return
    }
    if ($status.PortOpen) {
        throw "端口 $BackendPort 已被占用 (pids=$($status.PortPids))，请先执行 stop 或释放端口"
    }
    $python = Get-BackendPython
    if (-not $python) { throw "未找到 backend/.venv。请先运行: manage.bat setup" }
    Ensure-LogDir
    $log = Join-Path $LogDir "backend-process.log"
    Set-Content -Path (Get-LogPointer "backend") -Value $log -Encoding ascii
    $launcher = Join-Path $RuntimeDir "start-backend.cmd"
    $lines = @(
        "@echo off",
        "cd /d `"$BackendDir`"",
        "`"$python`" -m app.serve local start --reload >> `"$log`" 2>&1"
    )
    Set-Content -Path $launcher -Value $lines -Encoding ASCII
    Write-Host "[start] 启动后端 -> http://$BackendHost`:$BackendPort"
    $proc = Start-Process -FilePath $launcher -WorkingDirectory $BackendDir -PassThru -WindowStyle Hidden
    Write-Pid "backend" $proc.Id
    Write-Host "[start] 后端 pid=$($proc.Id)，日志: $log"
}

function Start-Frontend {
    Ensure-RuntimeDir
    $status = Get-ServiceStatus "frontend" $FrontendPort "http://$BackendHost`:$FrontendPort/"
    if ($status.State -eq "running") {
        Write-Host "[start] 前端已在运行 (port=$FrontendPort)"
        return
    }
    if ($status.PortOpen) {
        throw "端口 $FrontendPort 已被占用 (pids=$($status.PortPids))，请先执行 stop 或释放端口"
    }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "未找到 npm，请先安装 Node.js" }
    if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
        throw "未找到 frontend/node_modules。请先运行: manage.bat setup"
    }
    $log = Get-LogFile "frontend"
    $launcher = Join-Path $RuntimeDir "start-frontend.cmd"
    $lines = @(
        "@echo off",
        "cd /d `"$FrontendDir`"",
        "set `"DEV_BACKEND_PORT=$BackendPort`"",
        "npm run dev -- --host $ListenAddress --port $FrontendPort --strictPort > `"$log`" 2>&1"
    )
    Set-Content -Path $launcher -Value $lines -Encoding ASCII
    Write-Host "[start] 启动前端 -> http://$BackendHost`:$FrontendPort"
    $proc = Start-Process -FilePath $launcher -WorkingDirectory $FrontendDir -PassThru -WindowStyle Hidden
    Write-Pid "frontend" $proc.Id
    Write-Host "[start] 前端 pid=$($proc.Id)，日志: $log"
}

function Wait-ServiceReady([string]$Name, [int]$Port, [string]$HealthUrl, [int]$TimeoutSec = 45) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        $s = Get-ServiceStatus $Name $Port $HealthUrl
        if ($s.State -eq "running") {
            Write-Host "[ready] $Name 已就绪"
            return $true
        }
        Start-Sleep -Seconds 1
    }
    Write-Host "[warn] $Name 在 ${TimeoutSec}s 内未就绪，请查看日志: $(Get-LogFile $Name)"
    return $false
}

function Show-Status {
    $backend = Get-ServiceStatus "backend" $BackendPort "http://$BackendHost`:$BackendPort/api/health"
    $frontend = Get-ServiceStatus "frontend" $FrontendPort "http://$BackendHost`:$FrontendPort/"
    Write-Host ""
    Write-Host "AcademicTranslate 本地环境状态"
    Write-Host ("=" * 56)
    foreach ($s in @($backend, $frontend)) {
        $health = if ($s.HealthOk) { "OK" } else { "NO" }
        $pidText = if ($null -ne $s.Pid) { $s.Pid } else { "-" }
        Write-Host ("{0,-9} {1,-22} pid={2,-8} port={3,-5} health={4}" -f $s.Name, $s.State, $pidText, $s.Port, $health)
        if ($s.PortPids) { Write-Host ("          listening pids: {0}" -f $s.PortPids) }
        Write-Host ("          log: {0}" -f $s.LogFile)
    }
    Write-Host ("=" * 56)
    Write-Host "后端健康: http://$BackendHost`:$BackendPort/api/health"
    Write-Host "前端页面: http://$BackendHost`:$FrontendPort/"
    Write-Host "监听地址: $ListenAddress（前端 $FrontendPort / 后端 $BackendPort）"
    Write-Host "其他设备访问: http://<本机局域网 IP>:$FrontendPort/"
    Write-Host ""
}

function Invoke-Setup {
    Write-Host ">>> 初始化本地环境"
    $venvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPython)) {
        Write-Host "[setup] 创建 backend/.venv ..."
        if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw "未找到 python，请先安装 Python 3.13+" }
        & python -m venv (Join-Path $BackendDir ".venv")
        $venvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
    } else {
        Write-Host "[setup] backend/.venv 已存在"
    }
    Write-Host "[setup] 安装后端依赖 ..."
    & $venvPython -m pip install -U pip
    & $venvPython -m pip install -r (Join-Path $BackendDir "requirements.txt")
    if ($LASTEXITCODE -ne 0) { throw "后端依赖安装失败" }
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw "未找到 npm，请先安装 Node.js" }
    $nodeModules = Join-Path $FrontendDir "node_modules"
    if (-not (Test-Path $nodeModules)) {
        Write-Host "[setup] 安装前端依赖 (npm install) ..."
        Push-Location $FrontendDir
        try { & npm install } finally { Pop-Location }
    } else {
        Write-Host "[setup] frontend/node_modules 已存在（如需重装请手动 npm install）"
    }
    Ensure-RuntimeDir
    Write-Host ""
    Write-Host "初始化完成。接下来可执行:"
    Write-Host "  manage.bat start"
    Write-Host "  manage.bat status"
    Write-Host "  manage.bat stop"
}

if ($Command -notin @("setup", "start", "stop", "status", "restart")) {
    Show-Usage
    exit 0
}
if ($Target -notin @("all", "backend", "frontend")) {
    throw "Target 只能是 all、backend 或 frontend"
}

if ($Command -ne "setup" -and $Command -ne "stop") {
    $BackendPort = Get-ConfiguredBackendPort
}

switch ($Command) {
    "setup" { Invoke-Setup }
    "start" {
        Write-Host ">>> 启动本地环境 ($Target)"
        if ($Target -in @("all", "backend")) {
            Start-Backend
            if (-not (Wait-ServiceReady "backend" $BackendPort "http://$BackendHost`:$BackendPort/api/health")) { exit 1 }
        }
        if ($Target -in @("all", "frontend")) {
            Start-Frontend
            if (-not (Wait-ServiceReady "frontend" $FrontendPort "http://$BackendHost`:$FrontendPort/")) { exit 1 }
        }
        Show-Status
    }
    "stop" {
        Write-Host ">>> 停止本地环境 ($Target)"
        if ($Target -in @("all", "frontend")) { Stop-ServiceByName "frontend" }
        if ($Target -in @("all", "backend")) { Stop-ServiceByName "backend" }
        Start-Sleep -Seconds 1
        Show-Status
    }
    "status" { Show-Status }
    "restart" {
        Write-Host ">>> 重启本地环境 ($Target)"
        if ($Target -in @("all", "frontend")) { Stop-ServiceByName "frontend" }
        if ($Target -in @("all", "backend")) { Stop-ServiceByName "backend" }
        Start-Sleep -Seconds 1
        if ($Target -in @("all", "backend")) {
            Start-Backend
            if (-not (Wait-ServiceReady "backend" $BackendPort "http://$BackendHost`:$BackendPort/api/health")) { exit 1 }
        }
        if ($Target -in @("all", "frontend")) {
            Start-Frontend
            if (-not (Wait-ServiceReady "frontend" $FrontendPort "http://$BackendHost`:$FrontendPort/")) { exit 1 }
        }
        Show-Status
    }
}
