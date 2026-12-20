# Strisce di confronto prima/dopo la stabilizzazione: capelli fermi e braccio in movimento.
# Uso: powershell -File tests\run_strips.ps1 <matte_originale> <matte_stab> <sorgente> <cartella_out>
param([string]$orig, [string]$stab, [string]$src, [string]$out)
$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
New-Item -ItemType Directory -Force $out | Out-Null
$cases = @(
    @{ name = "capelli"; x = 500; y = 290; t0 = 120 },
    @{ name = "capelli_moto"; x = 500; y = 290; t0 = 44 },
    @{ name = "braccio"; x = 852; y = 1659; t0 = 44 }
)
foreach ($c in $cases) {
    foreach ($m in @(@{ tag = "prima"; file = $orig }, @{ tag = "dopo"; file = $stab })) {
        $png = Join-Path $out ("{0}_{1}_f{2}.png" -f $c.name, $m.tag, $c.t0)
        & $py (Join-Path $PSScriptRoot "strip_flicker.py") $m.file $src $c.x $c.y $c.t0 8 288 $png
        if ($LASTEXITCODE -ne 0) { Write-Output "ERRORE su $png"; exit 1 }
    }
}
exit 0
