# Stabilizza il matte con piu' raggi e confronta ciascuno con l'originale (capelli).
# Uso: powershell -File tests\run_stab_varianti.ps1 <matte> <sorgente> <cartella_out> <raggio> [<raggio> ...]
param([string]$matte, [string]$src, [string]$out, [Parameter(ValueFromRemainingArguments = $true)][int[]]$raggi)
$root = Split-Path $PSScriptRoot -Parent
$py = Join-Path $root ".venv\Scripts\python.exe"
New-Item -ItemType Directory -Force $out | Out-Null
$stem = [IO.Path]::GetFileNameWithoutExtension($matte)
foreach ($r in $raggi) {
    $dir = Join-Path $out "r$r"
    New-Item -ItemType Directory -Force $dir | Out-Null
    Get-ChildItem $dir -Filter "*.mov" | Remove-Item -Force
    Get-ChildItem $dir -Filter "*.mp4" | Remove-Item -Force
    Write-Output "=== raggio $r ==="
    & $py (Join-Path $root "stabilizza.py") $matte $src --raggio $r --uscita $dir
    if ($LASTEXITCODE -ne 0) { Write-Output "ERRORE stabilizza raggio $r"; exit 1 }
    $stab = Join-Path $dir ($stem + "_stab.mov")
    & $py (Join-Path $PSScriptRoot "confronta_stab.py") $matte $stab $src $dir 2>$null
    if ($LASTEXITCODE -ne 0) { Write-Output "ERRORE confronto raggio $r"; exit 1 }
}
exit 0
