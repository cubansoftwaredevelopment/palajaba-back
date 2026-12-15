# Ejecutar siempre desde la carpeta backend (no desde venv\Scripts)
$BackendRoot = $PSScriptRoot
Set-Location $BackendRoot

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Write-Host "Node.js no está en el PATH. Hace falta para auditar dependencias con osv-scanner."
    exit 1
}

$RepoRoot = Split-Path $BackendRoot -Parent
& node (Join-Path $RepoRoot "palajaba-front\scripts\audit-osv.mjs")
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$env:PYTHONPATH = $BackendRoot
$otelPort = 4317
$otelListening = Get-NetTCPConnection -LocalPort $otelPort -State Listen -ErrorAction SilentlyContinue
if (-not $otelListening) {
    $aspire = Join-Path $env:LOCALAPPDATA "palajaba\aspire-17.0.1\aspire.exe"
    if (-not (Test-Path $aspire)) {
        $zip = Join-Path $env:LOCALAPPDATA "palajaba\aspire-cli-win-x64-17.0.1.zip"
        $bundle = Join-Path $env:LOCALAPPDATA "palajaba\aspire-17.0.1"
        New-Item -ItemType Directory -Force -Path (Split-Path $zip) | Out-Null
        if (-not (Test-Path $zip) -or (Get-Item $zip).Length -lt 100MB) {
            Write-Host "Descargando el panel de OpenTelemetry..."
            curl.exe -L --fail --retry 3 -o $zip "https://github.com/microsoft/aspire/releases/download/v17.0.1/aspire-cli-win-x64-17.0.1.zip"
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        Write-Host "Preparando el panel de OpenTelemetry..."
        if (Test-Path $bundle) { Remove-Item $bundle -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $bundle -Force
    }
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $aspire
    $start.WorkingDirectory = Split-Path $aspire
    $start.UseShellExecute = $false
    $start.Arguments = "dashboard run --allow-anonymous --non-interactive --nologo --frontend-url http://127.0.0.1:18888 --otlp-grpc-url http://127.0.0.1:4317 --otlp-http-url http://127.0.0.1:4318"
    [void][System.Diagnostics.Process]::Start($start)
    $deadline = (Get-Date).AddSeconds(120)
    do {
        Start-Sleep -Milliseconds 200
        $otelListening = Get-NetTCPConnection -LocalPort $otelPort -State Listen -ErrorAction SilentlyContinue
    } while (-not $otelListening -and (Get-Date) -lt $deadline)
}

$port = 8081
Get-NetTCPConnection -LocalPort $port -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process |
    Where-Object { $_.CommandLine -like "*uvicorn app.main:app*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

# Sin --reload en Windows: el worker hijo puede cargar código viejo del intérprete del sistema.
& "$BackendRoot\venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port $port
