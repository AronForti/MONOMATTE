# MONOMATTE - scarica i pesi di V-RMBG 3.0 (Bria) da Hugging Face, una volta sola.
#
# Prima di lanciarlo:
#   1. accedi (o registrati) su https://huggingface.co
#   2. apri https://huggingface.co/briaai/VRMBG-3.0 e chiedi l'accesso (licenza NON commerciale)
#   3. aspetta la mail di approvazione
# Poi: tasto destro su questo file > "Esegui con PowerShell".
# Se non hai ancora fatto il login, lo script lo chiede: incolla un token di tipo "Read"
# creato su https://huggingface.co/settings/tokens (il token resta solo sul tuo PC).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
$dest = Join-Path $root 'models\VRMBG-3.0'
$repo = 'briaai/VRMBG-3.0'
$code = 0

function Get-Weights {
    Write-Host "== Scarico $repo in $dest"
    & $py -m huggingface_hub.cli.hf download $repo --local-dir $dest
    return ($LASTEXITCODE -eq 0)
}

try {
    if (-not (Test-Path $py)) { throw 'Ambiente non installato: avvia prima Avvia_MONOMATTE.bat.' }
    if (-not (Get-Weights)) {
        Write-Host ''
        Write-Host 'Download rifiutato: serve il login a Hugging Face (e l''accesso approvato al modello).' -ForegroundColor Yellow
        & $py -m huggingface_hub.cli.hf auth login
        if ($LASTEXITCODE -ne 0) { throw 'Login Hugging Face non riuscito.' }
        if (-not (Get-Weights)) {
            throw "Download non riuscito. Controlla di avere l'accesso approvato su https://huggingface.co/$repo"
        }
    }
    if (-not (Test-Path (Join-Path $dest 'config.json'))) { throw "Download incompleto: manca config.json in $dest" }
    Write-Host ''
    Write-Host 'Pesi V-RMBG 3.0 pronti. Riavvia MONOMATTE e scegli il motore V-RMBG 3.0.' -ForegroundColor Green
}
catch {
    Write-Host "ERRORE: $($_.Exception.Message)" -ForegroundColor Red
    $code = 1
}
finally {
    Read-Host 'Premi Invio per chiudere'
}
exit $code
