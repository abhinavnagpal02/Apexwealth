@echo off
REM One-click rebalance for demos: for every user with targets, places the
REM suggested BUY/SELL orders so each portfolio returns to its exact target
REM allocation. The orders are real and appear in each user's order history.
REM
REM Needs the backend running on localhost:8000. Reads ADMIN_SECRET_KEY from backend\.env.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$line = Get-Content -LiteralPath '%~dp0backend\.env' | Where-Object { $_ -match '^ADMIN_SECRET_KEY=' } | Select-Object -First 1;" ^
  "if (-not $line) { Write-Host 'ADMIN_SECRET_KEY not found in backend\.env' -ForegroundColor Red; exit 1 }" ^
  "$key = $line.Substring('ADMIN_SECRET_KEY='.Length).Trim().Trim([char]34, [char]39);" ^
  "try {" ^
  "  $users = Invoke-RestMethod -Method Post -Uri 'http://localhost:8000/admin/rebalance-all' -Headers @{ 'X-Admin-Key' = $key };" ^
  "  if (-not $users) { Write-Host 'No users with targets to rebalance.' }" ^
  "  foreach ($u in $users) {" ^
  "    Write-Host ''; Write-Host $u.username -ForegroundColor Cyan;" ^
  "    if (-not $u.orders) { Write-Host '  already balanced - no trades needed' }" ^
  "    foreach ($o in $u.orders) { Write-Host ('  ' + $o.order_type + ' ' + $o.quantity + ' ' + $o.ticker + ' @ $' + $o.price_at_trade + '  ' + $o.status) }" ^
  "    $parts = $u.sectors | ForEach-Object { $_.sector_name + ' ' + [math]::Round([double]$_.current_percent, 1) + '%% (target ' + [double]$_.target_percent + ')' };" ^
  "    Write-Host ('  now: ' + ($parts -join ', '));" ^
  "  }" ^
  "  Write-Host ''; Write-Host 'All portfolios rebalanced.' -ForegroundColor Green" ^
  "} catch {" ^
  "  Write-Host ('Failed: ' + $_.Exception.Message) -ForegroundColor Red;" ^
  "  Write-Host 'Is the backend running on http://localhost:8000 ?'" ^
  "}"

echo.
pause
