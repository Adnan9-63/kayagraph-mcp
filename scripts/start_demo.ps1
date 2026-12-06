#!/usr/bin/env pwsh
$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

$env:HF_HUB_DISABLE_XET = "1"
$env:OLLAMA_KV_CACHE_TYPE = "q8_0"

# Ensure a fresh demo ledger DB while preserving .cache/parsed/ for instant warm PDFs
$DemoLedger = Join-Path $Root ".cache\kayagraph_ledger.db"
if (Test-Path $DemoLedger) { Remove-Item $DemoLedger -Force }

Write-Host "[KayaGraph] Checking Next.js standalone build..." -ForegroundColor Cyan
$StandaloneDir = Join-Path $Root "ui\.next\standalone"
$ServerJs = Join-Path $StandaloneDir "server.js"
if (-not (Test-Path $ServerJs)) {
    Push-Location (Join-Path $Root "ui")
    if (-not (Test-Path "node_modules")) { npm ci }
    npm run build
    Pop-Location
}

# Next.js standalone requires static & public assets synced into .next/standalone
$StaticSrc = Join-Path $Root "ui\.next\static"
$StaticDst = Join-Path $StandaloneDir ".next\static"
if (Test-Path $StaticSrc) {
    New-Item -ItemType Directory -Force -Path (Split-Path $StaticDst) | Out-Null
    Copy-Item -Path $StaticSrc -Destination (Split-Path $StaticDst) -Recurse -Force
}
$PublicSrc = Join-Path $Root "ui\public"
if (Test-Path $PublicSrc) {
    Copy-Item -Path $PublicSrc -Destination $StandaloneDir -Recurse -Force
}

Write-Host "[KayaGraph] Starting MCP + REST API bridge on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$ApiProc = Start-Process -FilePath "uv" `
    -ArgumentList @("run", "uvicorn", "src.api_bridge:app", "--host", "127.0.0.1", "--port", "8000") `
    -WorkingDirectory $Root `
    -PassThru

Write-Host "[KayaGraph] Starting Next.js standalone HITL UI on http://127.0.0.1:3000 ..." -ForegroundColor Cyan
$env:HOSTNAME = "127.0.0.1"
$env:PORT = "3000"
$UiProc = Start-Process -FilePath "node" `
    -ArgumentList @("server.js") `
    -WorkingDirectory $StandaloneDir `
    -PassThru

try {
    $Ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        try {
            $h = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 2
            $u = Invoke-WebRequest -Uri "http://127.0.0.1:3000" -UseBasicParsing -TimeoutSec 2
            if ($h.status -eq "ok" -and $u.StatusCode -eq 200) {
                $Ready = $true
                break
            }
        } catch {
            Start-Sleep -Seconds 1
        }
    }
    if (-not $Ready) {
        throw "KayaGraph demo servers did not become healthy within 60 seconds."
    }

    Write-Host "[KayaGraph] Running Pack A warm-up audit (zero cold-start lag)..." -ForegroundColor Yellow
    $WarmBody = '{"pack_id":"pack_a","deployment_mode":"cloud"}'
    $Warm = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/audit/run" -Method Post -ContentType "application/json" -Body $WarmBody -TimeoutSec 120
    Write-Host ("[KayaGraph] Ready! Warm run status=$($Warm.status), latency=$($Warm.telemetry.latency_ms)ms" ) -ForegroundColor Green
    Write-Host "  UI:   http://127.0.0.1:3000"
    Write-Host "  API:  http://127.0.0.1:8000/api/health"
    Write-Host "  MCP:  http://127.0.0.1:8000/mcp"
    Write-Host "Press Ctrl+C to stop both demo processes..."

    while ($true) {
        if ($ApiProc.HasExited -or $UiProc.HasExited) { break }
        Start-Sleep -Seconds 1
    }
} finally {
    if ($ApiProc -and -not $ApiProc.HasExited) { Stop-Process -Id $ApiProc.Id -Force }
    if ($UiProc -and -not $UiProc.HasExited) { Stop-Process -Id $UiProc.Id -Force }
}
