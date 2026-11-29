# Canary-проверка НОВОГО stealth-узла через ByeByeVPN.
#
# Сканер смотрит на IP «глазами цензора» и не требует VPN-соединения к узлу.
# ВАЖНО (из README ByeByeVPN): на ЭТОМ компьютере перед запуском нужно
# выключить любой VPN / zapret / GoodbyeDPI / прокси — иначе сканер
# корректно откажется выдавать вердикт (EXIT 5, UNRELIABLE).
#
# Использование:
#   .\scripts\stealth_canary.ps1 -Node 1.2.3.4 -Exe C:\tools\byebyevpn.exe
#
# Скачать экзешник: https://github.com/pwnnex/ByeByeVPN/releases/latest
param(
    [Parameter(Mandatory = $true)]
    [string]$Node,

    [string]$Exe = ".\byebyevpn.exe",

    [string]$OutDir = ".\canary",

    [string]$ExtraArgs = ""
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $Exe)) {
    throw "Не найден byebyevpn.exe: $Exe — укажите -Exe полным путём"
}
if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$report = Join-Path $OutDir "byebyevpn-$($Node -replace '[^\dA-Za-z]', '_')-$stamp.txt"

Write-Host "▶ Сканирую $Node как сторонний наблюдатель..."
Write-Host "  (убедитесь, что VPN/zapret/прокси на этом ПК ВЫКЛЮЧЕНЫ)"

$argList = @("scan", $Node)
if ($ExtraArgs) { $argList += $ExtraArgs.Split(" ", [System.StringSplitOptions]::RemoveEmptyEntries) }

& $Exe @argList 2>&1 | Tee-Object -FilePath $report
$code = $LASTEXITCODE

Write-Host ""
Write-Host "Отчёт: $report"
if ($code -eq 5) {
    Write-Warning "UNRELIABLE: на сканирующем ПК включён VPN/zapret/прокси. Выключите и повторите."
} elseif ($code -ne 0) {
    Write-Warning "Сканер завершился с кодом $code — посмотрите отчёт."
} else {
    Write-Host "Готово. Показывайте ключ клиентам ТОЛЬКО если вердикт сканера устраивает."
}
exit $code
