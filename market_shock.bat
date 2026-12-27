@echo off
REM One-click market shock for demos: moves a whole sector's prices at once so
REM investors' portfolios fall out of balance and their alert pop-ups fire.
REM
REM   Double-click             -> Energy +60%
REM   market_shock.bat Tech -40  -> Tech -40%   (sector: Tech, Banking or Energy)
REM
REM Needs the backend running on localhost:8000. Reads ADMIN_SECRET_KEY from backend\.env.

set "SECTOR=%~1"
set "PERCENT=%~2"
if "%SECTOR%"=="" set "SECTOR=Energy"
if "%PERCENT%"=="" set "PERCENT=60"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$line = Get-Content -LiteralPath '%~dp0backend\.env' | Where-Object { $_ -match '^ADMIN_SECRET_KEY=' } | Select-Object -First 1;" ^
  "if (-not $line) { Write-Host 'ADMIN_SECRET_KEY not found in backend\.env' -ForegroundColor Red; exit 1 }" ^
  "$key = $line.Substring('ADMIN_SECRET_KEY='.Length).Trim().Trim([char]34, [char]39);" ^
  "$body = @{ sector_name = '%SECTOR%'; percent = [decimal]'%PERCENT%' } | ConvertTo-Json;" ^
  "try {" ^
  "  $r = Invoke-RestMethod -Method Post -Uri 'http://localhost:8000/admin/market-shock' -Headers @{ 'X-Admin-Key' = $key } -ContentType 'application/json' -Body $body;" ^
  "  Write-Host ('Market shock applied: ' + $r.sector_name + ' ' + $r.percent + '%%') -ForegroundColor Green;" ^
  "  $r.stocks | ForEach-Object { Write-Host ('  ' + $_.ticker + '  now $' + $_.current_price) };" ^
  "  Write-Host ('Rebalancing alerts logged: ' + $r.alerts_logged);" ^
  "  Write-Host 'Logged-in users will see the alert pop-up within a few seconds.'" ^
  "} catch {" ^
  "  Write-Host ('Failed: ' + $_.Exception.Message) -ForegroundColor Red;" ^
  "  Write-Host 'Is the backend running on http://localhost:8000 ?'" ^
  "}"

echo.
pause
